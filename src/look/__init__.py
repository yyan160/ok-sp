"""新界面。改框架的地方都登记在这里，任何一步出错就全部还原，回到原来的界面。"""
from importlib import import_module
import json
from pathlib import Path

OPTION, SWITCH = '界面', '新界面'
VERSION = '3.0.26'  # 只在核对过的框架版本上装
_undo, _wins, _desks, _using, _kept = [], [], [], [], []


def option():
    """「设置」里的开关。两种界面都有这一项，随时能换回来。"""
    from ok import ConfigOption
    return ConfigOption(OPTION, {SWITCH: True}, description='改了以后，下次启动助手时生效。任务和设置不受影响。',
                        config_description={SWITCH: '关掉就用原版界面。'})


def wanted(folder):
    """这次启动用不用新界面。框架还没建好就要知道，所以直接读它存下的文件；没存过或读不出来就用默认的新界面。"""
    try:
        return json.loads(Path(folder, OPTION + '.json').read_text(encoding='utf-8')).get(SWITCH) is not False
    except (OSError, ValueError, AttributeError):
        return True


def _log(text, error=None):
    from ok import Logger
    logger = Logger.get_logger(__name__)
    logger.error(text, error) if error else logger.warning(text)


def _patch(owner, name, change):
    """换掉一处，记下怎么还原。"""
    had, raw, old = name in vars(owner), vars(owner).get(name), getattr(owner, name)
    new = now = change(old)
    if callable(new) and callable(old):
        def now(*args, **kwargs):
            return (new if _undo else old)(*args, **kwargs)
        # Qt 会记住控件用过的函数，还原以后仍去找它。所以换上去的一直留着不回收，还原以后改走原来的。
        _kept.append(now)
    setattr(owner, name, now)
    _undo.append(lambda: setattr(owner, name, raw) if had else delattr(owner, name))


def _after(owner, name, more):
    """原来的做完再做一步。建窗口时出错就撤掉整个新界面；已经在用了只记日志，不当着用户的面换界面。"""
    def change(original):
        def run(self, *args, **kwargs):
            result = original(self, *args, **kwargs)
            if _undo:
                try:
                    more(self)
                except Exception as error:
                    _log('新界面有一步没有做成', error) if _using else uninstall(error)
            return result
        return run
    _patch(owner, name, change)


def uninstall(error=None):
    """全部还原。"""
    from ok.ui.qt.kit import theme
    _log('新界面没有接上，已回到原来的界面', error)
    while _undo:
        _undo.pop()()
    for page in _desks:
        import_module('src.look.desk').detach(page)
    for win in _wins:
        import_module('src.look.shell').undress(win)
    _ordering(False)
    _desks.clear()
    _wins.clear()
    _using.clear()
    theme._refresh()


def _tasks(page):
    """任务页单独接，接不上只保留原来的任务页。"""
    _ordering(True)
    try:
        if import_module('src.look.desk').attach(page) is not False:
            _desks.append(page)
            return
        _log('任务页保留原来的样子')
    except Exception as error:
        _log('任务页没有接上，保留原来的样子', error)
    _ordering(False)


def _ordering(on):
    """一键日常只有在新任务页接上时才按用户排的先后做，原版界面里和以前完全一样。"""
    import_module('src.daily_flow.daily_order').shown = on


def install():
    """在建主窗口之前调用。返回是否装上。"""
    if _undo:
        return True
    try:
        from importlib.metadata import version
        if version('ok-script') != VERSION:
            _log(f'框架版本不是 {VERSION}，保留原来的界面')
            return False
        from PySide6.QtCore import QTimer

        from ok.ui.qt.kit import qss, theme
        from ok.ui.qt.MainWindow import MainWindow
        from ok.ui.qt.tasks.tasks_page import TasksPage
        from src.look import shell, style

        _undo.append(style.restore)
        style.fill()
        _patch(qss, '_TEMPLATE', lambda base: base + style.STYLE)
        _patch(theme, '_refresh', style.lazily)
        _patch(theme, 'accent', lambda _: lambda: theme.color('accent_fixed'))
        _patch(theme, 'color', lambda old: lambda name: old('on_go' if name == 'on_accent' else name))
        changes, afters = shell.patches()
        for item in changes:
            _patch(*item)
        for item in afters:
            _after(*item)

        def build(original):
            def run(win, *args, **kwargs):
                if _undo:
                    style.load()
                    style.fill()
                original(win, *args, **kwargs)
            return run

        def dress(win):
            _wins.append(win)
            shell.dress(win)
            QTimer.singleShot(0, win, lambda: win in _wins and _using.append(win))

        _patch(MainWindow, '__init__', build)
        _after(MainWindow, '__init__', dress)
        for name in ('add_page', 'remove_page', 'switch_to', '_build_lazy_page'):
            _after(MainWindow, name, shell.turned)
        _after(TasksPage, '__init__', _tasks)
        return True
    except Exception as error:
        uninstall(error)
        return False
