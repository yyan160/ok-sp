"""启动卡片。单独一个小进程，只用标准库和系统自带的画图接口：主程序导入界面时会一顿一顿，它照样每帧都动。

用法：start_card.py <助手文件夹>。从标准输入读一行主窗口句柄，就边淡出边让主窗口淡入；主程序退出或出错时直接收起。"""
import ctypes
import json
import sys
import threading
import time
from ctypes import Structure, byref, c_byte, c_float, c_int, c_uint, c_void_p, c_wchar_p
from math import cos, exp, pi, sin, sqrt
from pathlib import Path

WIDE, HIGH, PAD, ROUND = 236, 84, 40, 26  # 卡片大小、四周留给影子的地方、圆角，按 100% 缩放写
EDGE = 18                                 # 离屏幕右下角多远
IN, OUT, SWAP = .42, .30, .46             # 出现、收起、主窗口浮出来各用几秒
RISE = 20                                 # 主窗口边淡入边往上浮这么多
SLOW = 6.                                 # 没有记录时，当作要这么久才能打开

# (卡片上下两色, 边, 字, 小字, 圈的头尾两色, 圈底, 影子, 影子多深)，和四套外观对应
LOOK = {
    ('纯色', True): ('#24262d', '#17181d', '#3affffff', '#f5f2eb', '#c5ccdc', '#f6dfae', '#e3bd7b', '#26ffffff', '#000000', .62),
    ('纯色', False): ('#ffffff', '#f4f5fa', '#24343e70', '#171a24', '#3d445a', '#8a97ee', '#4f5dc4', '#1f28305a', '#404c80', .26),
    ('渐变', True): ('#22436b', '#12294e', '#46ffffff', '#f5f2eb', '#d3d9e6', '#f6dfae', '#e3bd7b', '#2effffff', '#010208', .56),
    ('渐变', False): ('#f7faff', '#dbe8fa', '#c8ffffff', '#171a24', '#3d445a', '#8a97ee', '#4f5dc4', '#2628305a', '#424a8f', .30)}


def look(folder):
    """上次选的底色和深浅。读不出来就用默认的。"""
    def read(name, key, default):
        try:
            return json.loads((folder/'configs'/name).read_text('utf-8')).get(key, default)
        except (OSError, ValueError, AttributeError):
            return default
    mode = str(read('ui_config.json', 'theme', 'auto')).lower()
    if mode not in ('dark', 'light'):
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as key:
                mode = 'light' if winreg.QueryValueEx(key, 'AppsUseLightTheme')[0] else 'dark'
        except OSError:
            mode = 'dark'
    found = read('look.json', 'background', '纯色'), mode == 'dark'
    return LOOK.get(found, LOOK['纯色', mode == 'dark'])


def argb(text, more=1.):
    text = text.lstrip('#')
    value = int(text if len(text) == 8 else 'ff'+text, 16)
    return (round((value >> 24)*more) << 24) | value & 0xffffff


def mix(a, b, t):
    """两个颜色之间，结果不透明。"""
    a, b = argb(a) & 0xffffff, argb(b) & 0xffffff
    return 0xff << 24 | sum(round((a >> k & 255)*(1-t)+(b >> k & 255)*t) << k for k in (0, 8, 16))


def spring(t, period, damping=.86):
    """0 走到 1，轻轻过头再停稳。"""
    if t <= 0:
        return 0.
    if t >= period*3:
        return 1.
    w = 2*pi/period
    fast = w*sqrt(1-damping*damping)
    return 1-exp(-damping*w*t)*(cos(fast*t)+damping*w/fast*sin(fast*t))


def ease(t):
    t = min(1., max(0., t))
    return 1-(1-t)**3


class Rect(Structure):
    _fields_ = [(name, c_float) for name in 'xywh']


class Canvas:
    """一块带透明度的内存图，用 GDI+ 往上画。坐标和字号都按 100% 缩放写。"""

    def __init__(self, wide, high, scale):
        self.gp, gdi = ctypes.windll.gdiplus, ctypes.windll.gdi32
        for name in ('CreateCompatibleDC', 'CreateDIBSection', 'SelectObject'):
            getattr(gdi, name).restype = c_void_p
        self.w, self.h, self.scale = round(wide*scale), round(high*scale), scale
        header = (ctypes.c_int32*10)(40, self.w, -self.h, 1 | 32 << 16, 0, 0, 0, 0, 0, 0)
        self.bits = c_void_p()
        self.dc = c_void_p(gdi.CreateCompatibleDC(None))
        self.map = c_void_p(gdi.CreateDIBSection(self.dc, header, 0, byref(self.bits), None, 0))
        gdi.SelectObject(self.dc, self.map)
        self.image, self.g = c_void_p(), c_void_p()
        self.gp.GdipCreateBitmapFromScan0(self.w, self.h, self.w*4, 0xE200B, self.bits, byref(self.image))
        self.gp.GdipGetImageGraphicsContext(self.image, byref(self.g))
        for name, value in (('SmoothingMode', 4), ('PixelOffsetMode', 4), ('InterpolationMode', 7), ('TextRenderingHint', 4)):
            getattr(self.gp, 'GdipSet'+name)(self.g, value)
        self.gp.GdipScaleWorldTransform(self.g, c_float(scale), c_float(scale), 0)

    def path(self, x, y, w, h, r):
        path = c_void_p()
        self.gp.GdipCreatePath(0, byref(path))
        for px, py, start in ((x, y, 180), (x+w-2*r, y, 270), (x+w-2*r, y+h-2*r, 0), (x, y+h-2*r, 90)):
            self.gp.GdipAddPathArc(path, *map(c_float, (px, py, 2*r, 2*r, start, 90)))
        self.gp.GdipClosePathFigure(path)
        return path

    def brush(self, color, end=None, box=None):
        brush = c_void_p()
        if end is None:
            self.gp.GdipCreateSolidFill(c_uint(color), byref(brush))
        else:
            self.gp.GdipCreateLineBrushFromRectWithAngle(byref(Rect(*box)), c_uint(color), c_uint(end), c_float(90), 0, 3, byref(brush))
        return brush

    def fill(self, box, r, *colors):
        path, brush = self.path(*box, r), self.brush(*colors, *([None] if len(colors) == 1 else []), box=box)
        self.gp.GdipFillPath(self.g, brush, path)
        self.gp.GdipDeleteBrush(brush), self.gp.GdipDeletePath(path)

    def line(self, box, r, color, width):
        path, pen = self.path(*box, r), c_void_p()
        self.gp.GdipCreatePen1(c_uint(color), c_float(width), 2, byref(pen))
        self.gp.GdipDrawPath(self.g, pen, path)
        self.gp.GdipDeletePen(pen), self.gp.GdipDeletePath(path)

    def arc(self, x, y, r, start, sweep, color, width):
        pen = c_void_p()
        self.gp.GdipCreatePen1(c_uint(color), c_float(width), 2, byref(pen))
        self.gp.GdipDrawArc(self.g, pen, *map(c_float, (x-r, y-r, 2*r, 2*r, start, sweep)))
        self.gp.GdipDeletePen(pen)

    def dot(self, x, y, r, color):
        brush = self.brush(color)
        self.gp.GdipFillEllipse(self.g, brush, *map(c_float, (x-r, y-r, 2*r, 2*r)))
        self.gp.GdipDeleteBrush(brush)

    def text(self, words, x, y, size, color, bold=False):
        family, font, brush, form = c_void_p(), c_void_p(), self.brush(color), c_void_p()
        for name in ('Microsoft YaHei UI', 'Microsoft YaHei', 'Segoe UI'):
            if not self.gp.GdipCreateFontFamilyFromName(c_wchar_p(name), None, byref(family)):
                break
        self.gp.GdipCreateFont(family, c_float(size), int(bold), 2, byref(font))
        self.gp.GdipStringFormatGetGenericTypographic(byref(form))
        self.gp.GdipDrawString(self.g, c_wchar_p(words), -1, font, byref(Rect(x, y, 400, 60)), form, brush)
        self.gp.GdipDeleteFont(font), self.gp.GdipDeleteFontFamily(family), self.gp.GdipDeleteBrush(brush)

    def picture(self, path, x, y, side):
        """圆形的头像。"""
        image, clip = c_void_p(), c_void_p()
        if self.gp.GdipLoadImageFromFile(c_wchar_p(str(path)), byref(image)):
            return
        self.gp.GdipCreatePath(0, byref(clip))
        self.gp.GdipAddPathEllipse(clip, *map(c_float, (x, y, side, side)))
        self.gp.GdipSetClipPath(self.g, clip, 0)
        self.gp.GdipDrawImageRect(self.g, image, *map(c_float, (x, y, side, side)))
        self.gp.GdipResetClip(self.g)
        self.gp.GdipDeletePath(clip), self.gp.GdipDisposeImage(image)


class Card:
    def __init__(self, folder, scale):
        token = c_void_p()
        ctypes.windll.gdiplus.GdiplusStartup(byref(token), (c_uint*6)(1), None)
        self.colors = look(folder)
        size = WIDE+2*PAD, HIGH+2*PAD, scale
        self.base, self.canvas = Canvas(*size), Canvas(*size)
        top, end, edge, ink, soft, _, _, track, shade, deep = self.colors
        board, box = self.base, (PAD, PAD, WIDE, HIGH)
        far, near = PAD-10, -16  # 影子从外到里一圈圈叠上去，两头慢中间快，往下偏一点
        for i in range(far, near, -1):
            k = (far-i+.5)/(far-near)
            board.fill((PAD-i, PAD-i+8, WIDE+2*i, HIGH+2*i), ROUND+i, argb(shade, deep*6*k*(1-k)/(far-near)))
        board.fill(box, ROUND, argb(top), argb(end))
        board.line((PAD+.5, PAD+.5, WIDE-1, HIGH-1), ROUND-.5, argb(edge), 1)
        self.at = PAD+HIGH/2, PAD+HIGH/2, 27.
        x, y, r = self.at
        board.picture(folder/'assets'/'ok-sp.png', x-21, y-21, 42)
        board.arc(x, y, r, 0, 360, argb(track), 3)
        board.text('ok-sp助手', PAD+HIGH+4, PAD+20, 17, argb(ink), True)
        board.text('正在打开', PAD+HIGH+4, PAD+45, 13, argb(soft))
        self.board = board

    def draw(self, done, beat):
        """done 是圈走了多少，beat 让圈头的光一明一暗。"""
        canvas = self.canvas
        ctypes.memmove(canvas.bits, self.base.bits, canvas.w*canvas.h*4)
        x, y, r = self.at
        head, tail = self.colors[5:7]
        sweep, parts = 360*max(.012, done), 48
        for i in range(parts):  # 从尾到头一小段一小段加深。用不透明的颜色，接缝叠在一起也看不出来
            canvas.arc(x, y, r, -90+sweep*i/parts, sweep/parts+(1.5 if i < parts-1 else 0),
                       mix(self.colors[1], tail, .34+.66*(i+1)/parts), 3)
        angle = (sweep-90)*pi/180
        hx, hy, glow = x+r*cos(angle), y+r*sin(angle), .5+.5*sin(beat*2*pi/1.6)
        for k in range(6, 0, -1):
            canvas.dot(hx, hy, 1.6+k*(.95+.35*glow), argb(head, .055+.03*glow))
        canvas.dot(hx, hy, 2.6, argb(head))
        return canvas


class Blend(Structure):
    _fields_ = [('op', c_byte), ('flags', c_byte), ('alpha', ctypes.c_ubyte), ('format', c_byte)]


class Point(Structure):
    _fields_ = [('x', c_int), ('y', c_int)]


class Window:
    """贴在主屏右下角、任务栏上方。鼠标能穿过去，不抢焦点。"""

    def __init__(self):
        self.user = user = ctypes.windll.user32
        user.SetProcessDpiAwarenessContext(c_void_p(-4))
        for name in ('CreateWindowExW', 'GetModuleHandleW', 'MonitorFromPoint'):
            getattr(user if name != 'GetModuleHandleW' else ctypes.windll.kernel32, name).restype = c_void_p
        monitor = c_void_p(user.MonitorFromPoint(Point(0, 0), 1))
        info = (ctypes.c_int32*10)(40)
        user.GetMonitorInfoW(monitor, info)
        dpi = c_uint(96), c_uint(96)
        ctypes.windll.shcore.GetDpiForMonitor(monitor, 0, byref(dpi[0]), byref(dpi[1]))
        self.scale, self.right, self.bottom = dpi[0].value/96, info[7], info[8]
        # 0x80800A8：置顶、鼠标穿过、不进任务栏、带透明度、不抢焦点；0x80000000：没有边框
        self.hwnd = c_void_p(user.CreateWindowExW(0x080800A8, c_wchar_p('Static'), None, c_uint(0x80000000), 0, 0, 1, 1,
                                                  None, None, None, None))

    def show(self, canvas, alpha, drop):
        """alpha 是整张的不透明度，drop 是往下沉多少。"""
        k = self.scale
        at = Point(round(self.right-(WIDE+PAD+EDGE)*k), round(self.bottom-(HIGH+PAD+EDGE-drop)*k))
        self.user.UpdateLayeredWindow(self.hwnd, None, byref(at), byref(Point(canvas.w, canvas.h)), canvas.dc,
                                      byref(Point(0, 0)), 0, byref(Blend(0, 0, round(255*min(1., max(0., alpha))), 1)), 2)
        self.user.ShowWindow(self.hwnd, 4)
        message = (ctypes.c_byte*64)()
        while self.user.PeekMessageW(message, None, 0, 0, 1):
            self.user.DispatchMessageW(message)


    def lift(self, main, place, drop, alpha):
        """主窗口的位置和不透明度。只发出去不等它处理，它忙着也不耽误这边。"""
        if drop is not None:
            self.user.SetWindowPos(c_void_p(main), None, place[0], place[1]+drop, 0, 0, 0x4215)
        self.user.SetLayeredWindowAttributes(c_void_p(main), 0, alpha, 2)

    def wait(self, began, least):
        """跟着屏幕刷新走，两帧至少隔 least 秒。"""
        ctypes.windll.dwmapi.DwmFlush()
        spent = time.perf_counter()-began
        if spent < least:
            time.sleep(least-spent)


def run(folder):
    orders, memory = [], folder/'cache'/'start_seconds.txt'

    def listen():
        line = sys.stdin.readline().strip()
        orders.append(int(line) if line.isdigit() else 0)

    threading.Thread(target=listen, daemon=True).start()
    try:
        usual = min(40., max(1.5, float(memory.read_text())))
    except (OSError, ValueError):
        usual = SLOW
    window, moving = Window(), c_int(1)
    window.user.SystemParametersInfoW(0x1042, 0, byref(moving), 0)  # 系统里关掉了动画效果时直接到位
    card, born = Card(folder, window.scale), time.perf_counter()
    main, left, done, last, place = 0, None, 0., born, (ctypes.c_int32*4)()
    while True:
        now = time.perf_counter()
        age, step, last = now-born, now-last, now
        if left is None and orders:
            left, main = now, orders[0]
            if main:
                window.user.GetWindowRect(c_void_p(main), place)
                rise = 0 if window.user.IsZoomed(c_void_p(main)) else RISE*window.scale
                try:
                    memory.parent.mkdir(exist_ok=True)
                    memory.write_text(f'{age:.2f}')
                except OSError:
                    pass
        # 平时按上次用的时间慢慢走，越往后越慢；打开以后很快走满
        goal = 1. if left is not None and main else .95*(1-exp(-2.6*age/usual))
        done += (goal-done)*(1-exp(-step*(14 if left is not None else 6)))
        gone = 0. if left is None else now-left
        if main:
            k = min(1., gone/SWAP) if moving.value else 1.
            drop = round(rise*(1-spring(gone, SWAP, .92))) if k < 1 else 0
            window.lift(main, place, drop if rise else None, round(255*k*k*(3-2*k)))
        if not moving.value:
            if left is not None:
                return
            window.show(card.draw(done, 0.), 1., 0.)
            time.sleep(.2)
            continue
        wait = .10 if main else 0.  # 先看到圈走满，再收起
        fade = ease((gone-wait)/OUT) if gone > wait else 0.
        window.show(card.draw(done, age), ease(age/.22)*(1-fade), 16*(1-spring(age, IN))+12*fade)
        if left is not None and gone > max(SWAP, OUT+wait):
            return
        window.wait(now, .007 if left is not None or age < 1 else .015)  # 加载时 60 帧就够，少占处理器


if __name__ == '__main__':
    run(Path(sys.argv[1]))
