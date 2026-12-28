"""Shared launcher metadata and read-only control data. No session or input driver."""

LAUNCHER_TITLE = "白银之城"
LAUNCHER_NAMES = ("Launcher.exe", "SilverPalaceLauncherCN.exe", "SilverPalaceLauncherGlobal.exe")
LAUNCHER_EXES = {name.casefold() for name in LAUNCHER_NAMES}
GLOBAL_ROOT = "silverpalacelauncherglobal"
CN_ROOT = "silverpalacelaunchercn"


def global_install(game_path):
    """只匹配完整目录名，避免把备份目录或相似文件名当成国际服。"""
    return bool(game_path) and GLOBAL_ROOT in str(game_path).replace('\\', '/').casefold().split('/')


def _edition_flags(path_or_exe, title=""):
    parts = [part for part in str(path_or_exe or "").replace('\\', '/').casefold().split('/') if part]
    base = parts[-1] if parts else ""
    has_global = (GLOBAL_ROOT in parts or base == GLOBAL_ROOT + ".exe"
                  or "global" in str(title or "").casefold())
    has_cn = CN_ROOT in parts or base == CN_ROOT + ".exe"
    return has_global, has_cn


def launcher_edition_conflict(path_or_exe, title=""):
    """路径或文件名同时出现国服与国际服标识时为 True。"""
    has_global, has_cn = _edition_flags(path_or_exe, title)
    return has_global and has_cn


def launcher_edition(path_or_exe, title=""):
    """返回 'global'、'cn' 或 None（通用名且无明确归属）。"""
    has_global, has_cn = _edition_flags(path_or_exe, title)
    if has_global and not has_cn:
        return "global"
    if has_cn and not has_global:
        return "cn"
    return None


def launcher_button_status(button, uia, api):
    """Qt GameStatusButton 的文字在直接子控件上，矩形为屏幕坐标。"""
    children = button.FindAll(api.TreeScope_Children, uia.CreateTrueCondition())
    labels = []
    for index in range(children.Length):
        try:
            name = (children.GetElement(index).CurrentName or "").strip()
            if name:
                labels.append(name)
        except Exception:
            pass
    rect = button.CurrentBoundingRectangle
    return " ".join(labels), rect


def launcher_button_center(rect):
    return ((int(rect.left) + int(rect.right)) // 2,
            (int(rect.top) + int(rect.bottom)) // 2)
