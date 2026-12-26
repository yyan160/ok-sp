"""只解析源码，不导入游戏、Qt 或 OK。依赖边界见 docs/architecture.md。"""
import ast
from importlib.util import resolve_name
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
FLOW = 'src.daily_flow'
MODULES = FLOW + '.modules'
# modules 既有玩法，也有多个玩法共享的识别和执行组件。这里只允许后者互相引用。
SHARED = {'combat', 'fight_icon', 'finisher', 'qte', 'marker_walk', 'marker_vision'}
CORE = {FLOW + '.' + name for name in (
    'actions', 'contracts', 'frame_gate', 'journal', 'journal_parse', 'ocr', 'template_match',
    'turn_rate', 'orchestrator',
)} | {MODULES + '.' + name for name in SHARED}
PAGES = ('src.look', 'src.preview', 'src.workshop_page', 'src.axis_page', 'src.gacha.page', 'src.route_editor_page')
DATA = ('src.workshop', 'src.workshop_cloud', 'src.task_registry')
FLOW_AND_READERS = (FLOW, 'src.estate_reader')


def imports(tree, package):
    """包括函数内导入。from 包 import 模块 和 from 模块 import 成员均保留完整路径。"""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                yield node.lineno, item.name
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name('.' * node.level + (node.module or ''), package)
            for item in node.names:
                yield node.lineno, base + '.' + item.name


def under(name, *roots):
    return any(name == root or name.startswith(root + '.') for root in roots)


def check_edge(source, target):
    if under(source, *FLOW_AND_READERS):
        if under(target, 'src.tasks', *PAGES, 'PySide6', 'ok.ui'):
            return '流程层不导入任务入口或桌面界面，请由入口传入数据或回调'
        if source in CORE and under(target, MODULES):
            if not any(under(target, MODULES + '.' + name) for name in SHARED):
                return '公共能力不导入玩法，请在玩法侧组装识别器或策略'
        if source.startswith(MODULES + '.hotel') and under(target, MODULES + '.exploration'):
            return '旅馆没有小地图，寻路应独立于大世界探索'
    if under(source, *PAGES) and under(target, 'src.estate_input', 'src.estate_live',
                                      FLOW + '.key_runtime', 'pyautogui', 'pynput'):
        return '页面不直接引用游戏输入驱动，请通过任务入口运行'
    if under(source, *DATA) and under(target, *PAGES, 'PySide6', 'ok.ui', 'src.tasks'):
        return '工坊数据、传输和任务登记不依赖页面或任务类'


class ArchitectureTests(unittest.TestCase):
    def test_dependency_direction(self):
        errors = []
        for path in sorted((ROOT / 'src').rglob('*.py')):
            relative = path.relative_to(ROOT)
            parts = relative.with_suffix('').parts
            package = '.'.join(parts[:-1])
            source = package if path.stem == '__init__' else '.'.join(parts)
            if not under(source, *FLOW_AND_READERS, *PAGES, *DATA):
                continue
            tree = ast.parse(path.read_text(encoding='utf-8-sig'), filename=str(relative))
            for line, target in imports(tree, package):
                reason = check_edge(source, target)
                if reason:
                    errors.append(f'{relative.as_posix()}:{line} {source} -> {target}  {reason}')
        if errors:
            self.fail('请核对 docs/architecture.md\n' + '\n'.join(errors))

    def test_hotel_uses_player_instead_of_a_mode_switch(self):
        path = ROOT / 'src/daily_flow/modules/combat.py'
        tree = ast.parse(path.read_text(encoding='utf-8-sig'))
        functions = {f.name: f for f in tree.body if isinstance(f, ast.FunctionDef)}
        args = functions['run_combat'].args
        names = {a.arg for a in args.posonlyargs + args.args + args.kwonlyargs}
        self.assertNotIn('hotel', names, '旅馆专属判断由 RoomPlayer 提供，不恢复 hotel 开关')

    def test_relative_and_local_imports(self):
        code = ('import sys, src.daily_flow.modules.hotel_walk as walk\n'
                'def f():\n'
                '    from . import hotel_door as door\n'
                '    from ..modules.vine import Player\n'
                '    from src import tasks\n')
        found = [(line, target) for line, target in imports(ast.parse(code), MODULES)
                 if check_edge(MODULES + '.combat', target)]
        self.assertEqual(found, [(1, MODULES + '.hotel_walk'), (3, MODULES + '.hotel_door'),
                                 (4, MODULES + '.vine.Player'), (5, 'src.tasks')])

    def test_boundaries_and_exceptions(self):
        for source, target in [
            ('hotel_walk', MODULES + '.exploration.locate.Fix'),
            ('marker_walk', MODULES + '.hotel_walk'),
            ('combat', MODULES + '.training_run'),
            ('combat', MODULES + '.training_combat_nav'),
            ('estate', 'src.tasks.EstateTask.GameEstateTask'),
            ('estate', 'src.tasks.EstateTask.read_estate'),
            ('estate_assist', 'src.tasks.EstateTask.read_estate'),
        ]:
            self.assertTrue(check_edge(MODULES + '.' + source, target), target)
        self.assertTrue(check_edge('src.estate_reader', 'src.tasks.EstateTask.read_estate'))
        self.assertIsNone(check_edge(MODULES + '.estate', 'src.estate_reader.read_estate'))
        self.assertTrue(check_edge('src.look.desk', 'src.estate_live.LiveInput'))
        self.assertTrue(check_edge('src.workshop_cloud', 'src.workshop_page'))
        self.assertTrue(check_edge('src.task_registry', 'src.tasks.HotelTask'))
        self.assertTrue(check_edge(FLOW + '.actions', 'PySide6.QtWidgets'))
        self.assertIsNone(check_edge(MODULES + '.hotel_fight', MODULES + '.combat.Player'))
        self.assertIsNone(check_edge(MODULES + '.marker_walk', MODULES + '.marker_vision.QUEST'))
        self.assertIsNone(check_edge(MODULES + '.hotel_walk', FLOW + '.turn_rate'))
        self.assertIsNone(check_edge('src.workshop_page', 'src.workshop_cloud.Client'))
