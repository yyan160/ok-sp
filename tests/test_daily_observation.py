"""单帧识别器应能独立读取文字框，不必先初始化总览分派。"""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest


class DailyObservationTests(unittest.TestCase):
    def test_reader_imports_stay_one_way_even_inside_functions(self):
        from tests.test_architecture import module_edges, under
        root = Path(__file__).resolve().parents[1]
        for name in ('daily_observation', 'mail', 'signin', 'training', 'rewards'):
            path = Path('src') / (name + '.py')
            _, (_, edges) = module_edges(path, (root / path).read_bytes())
            for line, target in edges:
                forbidden = 'src' if name == 'daily_observation' else 'src.daily'
                self.assertFalse(under(target, forbidden), f'{path}:{line} 不应依赖 {target}')

    def test_readers_do_not_import_dispatcher(self):
        # 主进程可能已经加载了总览和界面。用新解释器检查首次导入和局部导入。
        code = """
import sys
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
from src import mail, rewards, signin, training
training.refine_target_prices(SimpleNamespace(shape=(0, 0)), [], None)
if 'src.daily' in sys.modules:
    raise AssertionError('读取器反向加载了总览分派')
"""
        child = subprocess.run([sys.executable, '-I', '-S', '-B', '-X', 'utf8', '-c', code,
                                str(Path(__file__).resolve().parents[1])],
                               capture_output=True, encoding='utf8', timeout=30)
        self.assertEqual(child.returncode, 0, child.stderr)

    def test_daily_keeps_original_imports(self):
        from src import daily, daily_observation, mail, rewards, signin, training
        for name in ('Word', 'Item', 'Observation', 'words_from_boxes', 'RATIO', 'STATES',
                     'UNKNOWN', 'READY', 'TODO', 'DONE', 'ROAM', 'TRAIN', 'ESTATE'):
            self.assertIs(getattr(daily, name), getattr(daily_observation, name), name)
        for reader in (mail, rewards, signin, training):
            self.assertIs(reader.Observation, daily.Observation)
        self.assertIs(daily._ratio, daily_observation.parse_ratio)
        self.assertIs(training._ratio, daily._ratio)

    def test_text_coordinates_and_ratio_limits(self):
        from src.daily import Word, _ratio, words_from_boxes
        boxes = [SimpleNamespace(name=' １ ／ ２ ', x=80, y=15, width=40, height=20),
                 SimpleNamespace(name='  ')]
        words = list(words_from_boxes(boxes, 200, 100))
        self.assertEqual(words, [Word('1/2', .5, .25)])
        self.assertEqual(_ratio(words[0].text), (1, 2))
        self.assertEqual(_ratio('0/9999'), (0, 9999))
        for bad in ('0/0', '3/2', '1/10000', '1/2+'):
            self.assertIsNone(_ratio(bad), bad)
