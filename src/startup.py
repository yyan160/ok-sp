"""普通桌面启动时先显示卡片，主窗口画好以后再准备文字识别。"""
import subprocess
import sys

SWAP = 540  # 主窗口淡入要多少毫秒。start_card.py 里用的时间比它短，到点后窗口一定完整显示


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
    card, closed = _card(folder), False

    def close(window=0):
        """window 是画好第一帧、还透明着的主窗口，交给卡片淡入。返回卡片还在不在。"""
        nonlocal closed
        if closed:
            return False
        closed = True
        lock.Close()
        if card is None:
            return False
        try:
            card.stdin.write(f'{window}\n'.encode())
            card.stdin.close()
        except OSError:
            return False
        return card.poll() is None

    try:
        main(close)
    finally:
        close()


def _card(folder):
    """卡片是单独的小进程，导入界面时主程序会一顿一顿，它照样动。开不起来就不显示，不影响启动。"""
    try:
        return subprocess.Popen([sys.executable, '-I', '-S', '-X', 'utf8', str(folder/'src'/'start_card.py'), str(folder)],
                                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    except OSError:
        return None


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

    def painted(window):
        from PySide6.QtCore import QTimer
        if close(int(window.winId())):
            # 淡入的时候不加载识别，免得卡顿。卡片中途退出时，到点也会完整显示。
            QTimer.singleShot(SWAP, window, lambda: window.setWindowOpacity(1))
            QTimer.singleShot(SWAP, executor.init_default_ocr)
        else:
            window.setWindowOpacity(1)
            executor.init_default_ocr()

    from ok import og
    og.my_app.first_paint = painted
    return app
