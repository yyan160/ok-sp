"""用框架实际打包，检查导出的副本和原文件。"""
import importlib.util
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

import cv2
import numpy as np

from src import log_export


@unittest.skipUnless(importlib.util.find_spec('ok'), '需要 OK 运行库')
class LogExportTests(unittest.TestCase):
    def setUp(self):
        from ok.util import log_export as framework
        self.framework = framework
        self.enterContext(patch.object(framework, '_recent_files', framework._recent_files))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.images = self.root / '截图'
        self.images.mkdir()
        self.logs = self.root / '日志'
        self.logs.mkdir()

    def export(self, **options):
        log_export.install()
        result = self.framework.build_log_archive(
            self.root / '日志.zip', [(self.logs, 'logs')], [(self.images, '截图')], **options)
        return result, self.enterContext(ZipFile(result.path))

    def test_fit_before_budget_check(self):
        stamp = 1760000000
        text = '检查画面\r\n'.encode()
        (self.logs / '运行.log').write_bytes(text)
        (self.images / 'ocr_result.txt').write_bytes(text)
        frame = np.random.default_rng(1).integers(0, 256, (384, 2560, 3), dtype=np.uint8)
        png = cv2.imencode('.png', frame)[1].tobytes()
        for i in range(3):
            path = self.images / f'{i}.png'
            path.write_bytes(png)
            os.utime(path, (stamp - i, stamp - i))
        result, archive = self.export(max_bytes=1_000_000, now=stamp, max_age_seconds=1)
        self.assertGreater(len(png), 1_000_000)
        self.assertLess(result.size, 1_000_000)
        self.assertEqual(result.skipped_old, 1)
        self.assertEqual(archive.read('logs/运行.log'), text)
        self.assertEqual(archive.read('截图/ocr_result.txt'), text)
        self.assertEqual(result.included[-2:], ['截图/0.jpg', '截图/1.jpg'])
        for i in range(2):
            info = archive.getinfo(f'截图/{i}.jpg')
            self.assertEqual(info.date_time, time.localtime(stamp - 2*i)[:6])
            data = archive.read(info)
            self.assertTrue(data.startswith(b'\xff\xd8'))
            self.assertEqual(cv2.imdecode(np.frombuffer(data, np.uint8), 1).shape, (288, 1920, 3))
            path = self.images / f'{i}.png'
            self.assertEqual(path.read_bytes(), png)
            self.assertEqual(path.stat().st_mtime, stamp - i)
        self.assertEqual(len(list(self.images.iterdir())), 4)

    def test_bad_file_and_same_stem(self):
        (self.images / '失败.jpg').write_bytes(b'bad')
        frame = np.random.default_rng(2).integers(0, 256, (90, 160, 3), dtype=np.uint8)
        (self.images / '失败.png').write_bytes(cv2.imencode('.png', frame)[1])
        _, archive = self.export()
        self.assertEqual(archive.read('截图/失败.jpg'), b'bad')
        data = archive.read('截图/失败.jpeg')
        self.assertEqual(cv2.imdecode(np.frombuffer(data, np.uint8), 1).shape, frame.shape)

    def test_keep_transparency_and_small_files(self):
        frame = np.zeros((128, 256, 4), dtype=np.uint8)
        frame[:, :, :3] = np.random.default_rng(4).integers(0, 256, (128, 256, 3), dtype=np.uint8)
        hidden = cv2.imencode('.png', frame)[1].tobytes()
        tiny = cv2.imencode('.png', frame[:2, :2, :3])[1].tobytes()
        (self.images / '透明.png').write_bytes(hidden)
        (self.images / '小图.png').write_bytes(tiny)
        picture = cv2.imencode('.png', frame[:, :, :3])[1].tobytes()
        (self.logs / '日志.png').write_bytes(picture)
        _, archive = self.export()
        self.assertEqual(archive.read('截图/透明.png'), hidden)
        self.assertEqual(archive.read('截图/小图.png'), tiny)
        self.assertEqual(archive.read('logs/日志.png'), picture)

    def test_temp_failure_uses_original(self):
        frame = np.random.default_rng(3).integers(0, 256, (90, 160, 3), dtype=np.uint8)
        png = cv2.imencode('.png', frame)[1].tobytes()
        (self.images / '报错.png').write_bytes(png)
        with patch.object(log_export, 'TemporaryDirectory', side_effect=OSError) as create:
            _, archive = self.export()
        create.assert_called_once()
        self.assertEqual(archive.read('截图/报错.png'), png)

    def test_changed_interface_keeps_original(self):
        def changed(folders, cutoff, result, extra=None):
            return []

        with patch.object(self.framework, '_recent_files', changed):
            log_export.install()
            self.assertIs(self.framework._recent_files, changed)

        original = self.framework._recent_files
        with patch.object(self.framework, 'build_log_archive', changed):
            log_export.install()
            self.assertIs(self.framework._recent_files, original)
