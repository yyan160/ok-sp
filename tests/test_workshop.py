"""工坊的纯数据校验、离线示例和原生入口。网络只用替身，插件只解到临时目录。"""
import hashlib
from contextlib import nullcontext
import importlib.util
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from src import workshop as ws

OK = bool(importlib.util.find_spec('ok') and importlib.util.find_spec('PySide6'))


def entry(**kw):
    row = dict(id='helper', name='练习助手', repo='Example/Plugin', version='v1.0.2', asset='helper.zip',
               category='练习', description='查看剩余次数', sha256='a'*64, minimum='0.0.1')
    return dict(row, **kw)


def catalog(*items):
    return json.dumps({'schema': 1, 'plugins': items}).encode()


class CatalogTests(unittest.TestCase):
    def test_bundled(self):
        ws.parse_catalog((ws.ROOT / 'catalog.json').read_bytes())
        self.assertTrue(all((ws.ROOT / (p.id + '.py')).is_file() for p in ws.EXAMPLES))

    def test_find(self):
        p, = ws.parse_catalog(catalog(entry()))
        self.assertTrue(p.matches('example 剩余', '练习'))
        self.assertFalse(p.matches('example', '开发工具'))
        self.assertFalse(p.matches('不存在'))
        self.assertTrue(p.compatible)
        self.assertFalse(ws.Plugin(**entry(minimum='99.0.0')).compatible)

    def test_reject_malformed_or_ambiguous(self):
        for change in (dict(id='../path'), dict(id='con'), dict(id=ws.EXAMPLES[0].id),
                       dict(repo='https://github.com/a/b'), dict(repo='a/b?x'), dict(name='<img>'),
                       dict(version='v1/../../1'), dict(asset='bad.exe'), dict(asset='../p.zip'),
                       dict(sha256=''), dict(minimum='0.0'), dict(repo=''), dict(extra=True)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                ws.parse_catalog(catalog(entry(**change)))
        for data in (catalog(entry(), entry()), b'{}', b' '*(ws.LIMIT+1)):
            with self.assertRaises(ValueError):
                ws.parse_catalog(data)

    def test_refresh_only_uses_project_catalog(self):
        import sys
        response = Mock(status_code=200)
        response.iter_content.return_value = [catalog(entry())]
        client = Mock()
        client.get.return_value = nullcontext(response)
        with patch.dict(sys.modules, {'requests': client}):
            self.assertEqual(ws.refresh_catalog()[0].id, 'helper')
            self.assertEqual(client.get.call_args.args, (ws.CATALOG_URL,))
            response.iter_content.return_value = [b' '*ws.LIMIT, b'x']
            with self.assertRaises(ValueError):
                ws.refresh_catalog()
            response.status_code = 404
            with self.assertRaises(ValueError):
                ws.refresh_catalog()


@unittest.skipUnless(OK, '需要 ok-script 与 Qt')
class NativeTests(unittest.TestCase):
    def test_examples_can_be_installed_by_native_loader(self):
        from ok.core.plugin_staging import install_or_stage_plugin
        with tempfile.TemporaryDirectory() as folder:
            for item in ws.EXAMPLES:
                package = ws.prepare(item)
                try:
                    self.assertEqual(package.manifest['file_name'], item.id)
                    result = install_or_stage_plugin(package.path, import_base=folder)
                    self.assertFalse(result['restart_required'])
                    self.assertTrue((Path(result['folder']) / 'page.py').is_file())
                finally:
                    package.close()
                self.assertFalse(Path(package.path).exists())

    def test_community_installer_checks_id_version_digest_and_origin(self):
        from ok.core.plugins import prepare_local_plugin
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'helper.zip'
            with ZipFile(path, 'w') as archive:
                archive.writestr('manifest.json', json.dumps(dict(
                    file_name='helper', version='1.0.2', tasks=[['demo', 'Helper']])))
                archive.writestr('demo.py', 'raise AssertionError("must not import on preview")')
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            with patch('ok.core.plugins.download_plugin', side_effect=lambda asset: prepare_local_plugin(path)) as dl:
                for change in (dict(id='other'), dict(version='v2.0.0'), dict(sha256='b'*64), dict(minimum='88.0.0')):
                    with self.subTest(change=change), self.assertRaises(ValueError):
                        ws.prepare(ws.Plugin(**dict(entry(sha256=digest), **change)))
                package = ws.prepare(ws.Plugin(**entry(sha256=digest)))
                self.assertEqual(package.manifest['file_name'], 'helper')
                self.assertEqual(dl.call_args.args[0]['url'],
                                 'https://github.com/Example/Plugin/releases/download/v1.0.2/helper.zip')

    def test_search_refresh_and_confirm(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        from ok import og
        from src import workshop_page
        app = QApplication.instance() or QApplication([])
        window = SimpleNamespace(plugin_tab=Mock(_busy=False),
                                 app=SimpleNamespace(start_controller=SimpleNamespace(starting=False)),
                                 switch_to=Mock())
        manager = window.plugin_tab
        manager._confirm_import.return_value = False
        with (patch.object(og, 'executor', SimpleNamespace(onetime_tasks=[])),
              patch('ok.core.script_packager.scan_import_folders', return_value=[]) as scan,
              patch('ok.core.plugin_staging.pending_plugin_changes', return_value={}),
              tempfile.TemporaryDirectory() as temp,
              patch('ok.core.script_packager.get_ok_import_folder', return_value=temp)):
            page = workshop_page.build_page(window)
            self.addCleanup(page.deleteLater)
            page.resize(610, 490)
            page.show()
            app.processEvents()
            page.populate((ws.Plugin(**entry()),), '测试目录')
            page.search.setText('example')
            self.assertEqual([p.id for p, c in page.rows if not c.isHidden()], ['helper'])
            page.category.setCurrentIndex(page.category.findData('日常工具'))
            self.assertFalse(any(not c.isHidden() for _, c in page.rows))
            page.search.clear()
            self.assertEqual([p.id for p, c in page.rows if not c.isHidden()], ['oksp-energy'])
            page.install(ws.EXAMPLES[0])
            manager._start_job.assert_not_called()
            manager._confirm_import.return_value = True
            window.app.start_controller.starting = True
            page.install(ws.EXAMPLES[0])
            manager._start_job.assert_not_called()
            window.app.start_controller.starting = False
            page.install(ws.EXAMPLES[0])
            prepare, ready = manager._start_job.call_args.args
            package = prepare()
            try:
                ready(package)
                window.switch_to.assert_called_once_with(manager)
                manager._install_prepared.assert_called_once_with(package)
            finally:
                package.close()
            page.fetch()
            manager._start_job.call_args.kwargs['on_error']('offline')
            self.assertEqual(len(page.items), 3)
            self.assertTrue(page.refresh.isEnabled())
            page.install(ws.EXAMPLES[1])
            prepare, ready = manager._start_job.call_args.args
            another = prepare()
            window.app.start_controller.starting = True
            ready(another)
            self.assertFalse(Path(another.path).exists())
            manager._install_prepared.assert_called_once()
            window.app.start_controller.starting = False
            scan.return_value = [{'file_name': 'oksp-energy'}]
            page.rebuild()
            from ok.ui.qt.kit import Button
            state = lambda: next(c.findChild(Button).text() for p, c in page.rows if p.id == 'oksp-energy')
            self.assertEqual(state(), '已安装')
            rows = page.rows
            page.hide()
            page.show()
            self.assertIs(page.rows, rows)  # 再打开时插件没变，不重搭卡片
            scan.return_value = []
            page.hide()
            page.show()
            self.assertEqual(state(), '安装')
            page.close()
