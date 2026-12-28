"""新界面的还原记录。安装入口和各控件共用同一份，按登记的逆序撤销。"""

undo_stack = []
_kept = []


def log(text, error=None):
    from ok import Logger
    logger = Logger.get_logger(__package__)
    logger.error(text, error) if error else logger.warning(text)


def patch(owner, name, change):
    """换掉一处，记下怎么还原。"""
    had, raw, old = name in vars(owner), vars(owner).get(name), getattr(owner, name)
    new = now = change(old)
    if callable(new) and callable(old):
        def now(*args, **kwargs):
            return (new if undo_stack else old)(*args, **kwargs)
        # Qt 会记住控件用过的函数，还原以后仍去找它。所以换上去的一直留着不回收，还原以后改走原来的。
        _kept.append(now)
    setattr(owner, name, now)
    undo_stack.append(lambda: setattr(owner, name, raw) if had else delattr(owner, name))


def restore(widget, undo):
    """控件可能已随父窗口销毁，只还原仍有效的实例。"""
    from shiboken6 import isValid
    undo_stack.append(lambda: undo() if isValid(widget) else None)
