"""纯视觉测试配置，按 ok-script 3.0.26 接口构造。"""
import os
import re

from src import task_registry as registry


VERSION = 'v0.0.38'
# 仅在 Mirror酱分配并核实资源 ID 后启用 OK 原生更新源。
MIRRORCHYAN_RID = 'Xicheng-Z_ok-sp'

# 来自实机核对的客户端标识。窗口标题可能带尾部空格，交给 OK 时保留原值。
GAME_EXE = 'SilverPalaceClient-Win64-Shipping.exe'
GAME_CLASS = 'UnrealWindow'
GAME_TITLE_RE = re.compile(r'^\s*SilverPalace\s*\Z')


def blur_area(width, height):
    """屏幕左下 UID 区域的模糊遮挡，供「设置 → 基础选项 → 启用模糊」使用。

    区域取自左下 UID 框，按参考分辨率 1920x1080 等比换算。
    """
    from ok import Box  # 延迟导入，保持 config 可跨平台加载
    return Box(width * 30 / 1920, height * 1045 / 1080,
                to_x=width * 240 / 1920, to_y=height * 1078 / 1080)


MANUAL_TASKS = registry.entries(registry.MANUAL)
PAGE_TASKS = registry.entries(registry.PAGE)
ASSIST_TASKS = registry.entries(registry.ASSIST)
TOOL_TASKS = registry.entries(registry.TOOL)
BACKGROUND_TASKS = registry.entries(registry.BACKGROUND)


def game_window(windows, class_name, *, allow_missing=False):
    matches = [(hwnd, title, exe, path) for hwnd, title, exe, path in windows
               if exe.casefold() == GAME_EXE.casefold() and title.strip() == 'SilverPalace'
               and class_name(hwnd) == GAME_CLASS]
    if not matches and allow_missing:
        return None
    if not matches:
        if allow_missing:
            return None
        raise RuntimeError('未找到白银之城。请打开游戏并保持窗口可见，然后重试连接。')
    if len(matches) != 1:
        raise RuntimeError('检测到多个游戏窗口。请只保留一个客户端，然后重试连接。')
    return matches[0]


def build_config(exe: str, hwnd_class: str = '', title: str | re.Pattern = '', *, diagnostics=False, child_session=None) -> dict:
    exe = exe.strip()
    if not re.fullmatch(r'[^<>:"/\\|?*\x00-\x1f]+\.exe', exe, re.I):
        raise ValueError('请填写任务管理器中的实际进程文件名（含 .exe），不要填写路径。')
    windows = {
        'exe': [exe],
        'start_exe': False,
        'capture_method': ['WGC', 'BitBlt_RenderFull', 'BitBlt'],
        'require_bg': False,
    }
    if hwnd_class.strip():
        windows['hwnd_class'] = hwnd_class.strip()
    if title:
        if not isinstance(title, (str, re.Pattern)):
            raise ValueError('窗口标题必须是字符串或正则表达式。')
        windows['title'] = title
    return {
        'gui': {'type': 'qt', 'window_size': {'width': 1200, 'height': 800, 'min_width': 900, 'min_height': 560}},
        'gui_title': 'ok-sp助手',
        'gui_icon': 'assets/ok-sp.ico',
        'version': VERSION,
        'mirrorchyan_rid': MIRRORCHYAN_RID,
        'debug': False,
        'custom_tasks': False,
        'plugin': not diagnostics,  # 启用原生插件管理，不开启 ok_tasks 脚本目录。
        'mcp': {'enabled': False},
        'config_folder': 'configs',
        'screenshots_folder': 'screenshots',
        'blur_area': blur_area,  # 设置 → 基础选项 → 启用模糊（防 OLED 烧屏）
        'windows': windows,
        'my_app': ['src.preview', 'Preview'],
        'locale': 'zh_CN',
        'ocr': {'auto_simplify': True, 'default': {'lib': 'onnxocr', 'params': {'use_openvino': True}}},
        'template_matching': {'coco_feature_json': 'assets/features.json', 'template_folder': 'assets/templates'},
        'about': 'QQ 交流群 698130590\n基于 ok-script（Copyright 2026 ok-oldking）\nhttps://github.com/ok-oldking/ok-script',
        'links': {'default': {'github': 'https://github.com/Xicheng-Z/ok-sp'}},
        'onetime_tasks': [list(item) for item in (TOOL_TASKS if diagnostics else MANUAL_TASKS + PAGE_TASKS)],
        'trigger_tasks': [list(item) for item in (BACKGROUND_TASKS if diagnostics else BACKGROUND_TASKS + ASSIST_TASKS)],
        **({'child_session': child_session} if child_session is not None else {}),
    }


def child_session_config(resolution=(1920, 1080)) -> dict:
    """Opt-in configuration enabling ok-script's child-session capture and agent."""
    if not (isinstance(resolution, (tuple, list)) and len(resolution) == 2
            and all(type(n) is int for n in resolution) and resolution in ((1920, 1080),)):
        raise ValueError('子会话当前仅开放已核对的 1920×1080 分辨率')
    return {'resolution': tuple(resolution)}


def child_selected(device_manager) -> bool:
    """当前截图方式是否为子会话。默认启动没有子会话配置，总是 False。"""
    return (bool(getattr(device_manager, 'child_session_config', None))
            and device_manager._active_capture() == 'ChildSession')


def host_input_ready(device_manager) -> bool:
    """宿主键鼠是否可用：没有选中子会话，切换没有失败，也没有切换在排队。默认启动总是 True。"""
    return (not child_selected(device_manager) and getattr(device_manager, '_ok_switch_failed', False) is not True
            and getattr(device_manager, '_ok_switch_seq', 0) == getattr(device_manager, '_ok_switch_applied_seq', 0))


def config_from_env() -> dict:
    return build_config(os.getenv('OK_SP_GAME_EXE', ''), os.getenv('OK_SP_WINDOW_CLASS', ''),
                        os.getenv('OK_SP_WINDOW_TITLE', ''), diagnostics=True)
