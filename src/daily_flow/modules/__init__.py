"""自动日常模块。未实现模块只暴露协议占位，不伪装为自动完成。"""

__all__ = ['EstateModule', 'UnavailableModule']


def __getattr__(name):
    """保留包级导入入口，读取其他玩法时不提前加载地产和输入依赖。"""
    if name == 'EstateModule':
        from .estate import EstateModule
        return EstateModule
    if name == 'UnavailableModule':
        from .unavailable import UnavailableModule
        return UnavailableModule
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


def __dir__():
    return sorted(set(globals()).union(__all__))
