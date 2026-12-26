"""普通桌面启动时先显示提示，主窗口画好以后再准备文字识别。"""
import threading


def desktop(main, folder):
    import hashlib
    import win32api
    import win32event

    # OK 到建执行器前才检查重复启动，还可能结束先开的进程。只挡住启动期间的第二次点击。
    name = 'ok-sp-start-' + hashlib.sha256(str(folder).lower().encode()).hexdigest()
    lock = win32event.CreateMutex(None, False, name)
    if win32api.GetLastError() == 183:
        lock.Close()
        return
    done = threading.Event()

    def close():
        if not done.is_set():
            done.set()
            picture.join()
            lock.Close()

    picture = threading.Thread(target=_picture, args=(folder / 'assets/ok-sp.ico', done), daemon=True)
    picture.start()
    try:
        main(close)
    finally:
        close()


def _picture(path, done):
    """单独处理窗口消息，等 Python 导入 Qt 时也能重画。"""
    import win32api
    import win32con as c
    import win32gui as gui

    def paint(hwnd, *_):
        dc, state = gui.BeginPaint(hwnd)
        try:
            gui.DrawIconEx(dc, 22, 22, icon, 52, 52, 0, None, c.DI_NORMAL)
            gui.SetBkMode(dc, c.TRANSPARENT)
            gui.SelectObject(dc, font)
            gui.SetTextColor(dc, win32api.RGB(246, 223, 174))
            gui.DrawText(dc, 'ok-sp 助手', -1, (94, 20, 320, 47), c.DT_SINGLELINE)
            gui.SetTextColor(dc, win32api.RGB(245, 242, 235))
            gui.DrawText(dc, '正在启动，请稍候…', -1, (94, 50, 320, 80), c.DT_SINGLELINE)
        finally:
            gui.EndPaint(hwnd, state)
        return 0

    icon = gui.LoadImage(0, str(path), c.IMAGE_ICON, 52, 52, c.LR_LOADFROMFILE)
    face = gui.LOGFONT()
    face.lfFaceName, face.lfHeight = 'Microsoft YaHei UI', -18
    font = gui.CreateFontIndirect(face)
    window = gui.WNDCLASS()
    window.hInstance = win32api.GetModuleHandle(None)
    window.lpszClassName = 'OkSpStarting'
    window.hbrBackground = gui.CreateSolidBrush(win32api.RGB(18, 41, 78))
    window.lpfnWndProc = {c.WM_PAINT: paint}
    gui.RegisterClass(window)
    try:
        x, y = (win32api.GetSystemMetrics(0) - 320) // 2, (win32api.GetSystemMetrics(1) - 96) // 2
        hwnd = gui.CreateWindowEx(c.WS_EX_NOACTIVATE | c.WS_EX_TOOLWINDOW | c.WS_EX_TOPMOST,
                                  window.lpszClassName, '', c.WS_POPUP | c.WS_DISABLED,
                                  x, y, 320, 96, 0, 0, window.hInstance, None)
        if not done.is_set():
            gui.ShowWindow(hwnd, c.SW_SHOWNOACTIVATE)
            gui.UpdateWindow(hwnd)
            while not done.wait(.05):
                gui.PumpWaitingMessages()
        gui.DestroyWindow(hwnd)
    finally:
        gui.UnregisterClass(window.lpszClassName, window.hInstance)
        gui.DeleteObject(font)
        gui.DestroyIcon(icon)


def create(factory, config, close):
    # OK 3.0.26 只在 default.lib 有值时预热。保留其余配置，让路径检查和任务注册照常执行。
    default = config['ocr']['default']
    lib = default['lib']
    default['lib'] = None
    try:
        app = factory(config)
    finally:
        default['lib'] = lib
    executor = app.task_executor
    app.app.start_controller.ocr_loading = lambda: (
        executor._ocr_init_thread is None or executor._ocr_init_thread.is_alive())

    def painted():
        close()
        executor.init_default_ocr()

    from ok import og
    og.my_app.first_paint = painted
    return app
