"""工坊连接测试。全部使用临时目录、内存 ZIP 和模拟请求。"""
from hashlib import sha256
from importlib.util import find_spec
from io import BytesIO
import json
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from zipfile import ZipFile

from src.workshop_cloud import Client, MAX_ZIP, parse


def record(**updates):
    data = dict(slug='helper', title='测试工具', description='计算', category='工具', version='1.2.0',
                minimum='0.0.1', hash='a'*64, id=18, revision=22, author='Helper', tags=['精力'],
                updated=10, downloads=4, likes=1, ratings=1, rating=5, liked=0, saved=0, follow=0,
                stars=0, notes='', status='published', bytes=12)
    return dict(data, **updates)


class CloudTests(TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.client = Client(folder=self.folder.name)

    @skipUnless(find_spec('requests'), '需要 requests')
    def test_versions_only_treats_missing_or_gone_as_taken_down(self):
        with TemporaryDirectory() as folder, patch('requests.request') as send:
            client = Client(folder=folder)
            response = send.return_value.__enter__.return_value
            for status in (404, 410):
                response.status_code = status
                self.assertEqual(client.versions(18), ())
            response.status_code = 503
            self.assertRaises(ValueError, client.versions, 18)

    def test_listing(self):
        with patch.object(self.client, 'request', return_value={'items': [record(), {}, record(slug='aux')]}):
            (work,), user = self.client.listing()
        self.assertFalse(user)
        self.assertTrue(work.matches('@helper SP-18 #精力', '工具'))
        self.assertFalse(work.matches('SP-20'))
        with patch.object(self.client, 'request', return_value={'items': [None]}):
            self.assertRaises(ValueError, self.client.listing)

    @skipUnless(find_spec('requests'), '需要 requests')
    def test_catalog_rejects_only_the_malformed_row(self):
        good = json.dumps(record()).encode()
        bad = [good[:-1] + b',"kind":"sample","kind":"plugin","schema":1}',
               good[:-1] + b',"extra":[{"rating":NaN}]}']
        with patch('requests.request') as send:
            response = send.return_value.__enter__.return_value
            response.status_code = 200
            response.iter_content.return_value = [b'{"items":[' + b','.join([*bad, good]) + b']}']
            items, _ = self.client.listing()
            self.assertEqual(items, (parse(record()),))
            for body in (b'{"items":[' + b','.join(bad) + b']}', b'{"items":[],"items":[]}',
                         b'{"items":[],"user":{"login":NaN}}'):
                response.iter_content.return_value = [body]
                self.assertRaises(ValueError, self.client.listing)

    def test_validation(self):
        for field, value in [('bytes', MAX_ZIP+1), ('hash', 'Z'*64), ('slug', 'oksp-energy'),
                             ('slug', '../abc'), ('revision', True), ('title', '<img>'), ('rating', 'nan')]:
            with self.subTest(field=field):
                self.assertRaises(ValueError, parse, record(**{field: value}))
        self.assertRaises(ValueError, Client, 'http://example.org')

    def test_share_code_requires_published_version(self):
        for status in ('pending', 'rejected', 'withdrawn'):
            with patch.object(self.client, 'request', return_value={'versions': [record(status=status)]}):
                self.assertRaises(ValueError, self.client.by_code, 18)

    def test_pairing(self):
        secret, code, url = self.client.pairing()
        challenge = sha256(secret.encode()).hexdigest()
        self.assertEqual(url, self.client.origin+'/#pair='+challenge)
        self.assertEqual(code, challenge[:8].upper())
        self.assertNotIn(secret, url)
        with patch.object(self.client, 'request', return_value={'pending': True}) as send:
            self.assertFalse(self.client.poll(secret))
            send.assert_called_once_with('auth/poll', {'secret': secret}, public=True)

    def test_published_only(self):
        versions = [record(status='pending'), record(revision=20)]
        with patch.object(self.client, 'request', return_value={'versions': versions}):
            self.assertEqual(self.client.by_code('18').revision, 20)
            self.assertRaises(ValueError, self.client.by_code, '19')

    @skipUnless(find_spec('ok') and find_spec('PySide6'), '需要桌面框架')
    def test_update_source(self):
        from ok.core.plugins import PLUGIN_SOURCE_FILE
        item = parse(record())
        directory = self.client.path.parent
        path = directory/item.id/PLUGIN_SOURCE_FILE
        path.parent.mkdir()
        def allowed(version='1.1.0'):
            return self.client.can_update(item, version, directory)
        self.assertFalse(allowed())
        for url, work, result in [(self.client.origin, 18, True), ('https://other.example', 18, False),
                                  (self.client.origin, 19, False)]:
            path.write_text(json.dumps(dict(workshop=url, work=work)), encoding='utf8')
            self.assertEqual(allowed(), result)
            self.assertFalse(allowed('1.2.0'))
            self.assertFalse(allowed('1.3.0'))

    @skipUnless(find_spec('ok') and find_spec('PySide6'), '需要桌面框架')
    def test_prepare(self):
        buf = BytesIO()
        with ZipFile(buf, 'w') as z:
            z.writestr('manifest.json', json.dumps(dict(file_name='helper', script_name='Helper',
                       version='1.2.0', tasks=[], custom_tabs=[['page', 'Page']])))
            z.writestr('page.py', 'raise RuntimeError()')
        data = buf.getvalue()
        row = record(bytes=len(data), hash=sha256(data).hexdigest())
        with patch.object(self.client, 'request', return_value=data) as download:
            for changes in [dict(status='pending'), dict(minimum='999.1.0')]:
                self.assertRaises(ValueError, self.client.prepare, parse(dict(row, **changes)))
            download.assert_not_called()
            for changes in [dict(hash='b'*64), dict(bytes=1), dict(slug='other'), dict(version='1.3.0')]:
                self.assertRaises(ValueError, self.client.prepare, parse(dict(row, **changes)))
            for metadata in (row, dict(row, kind='plugin', schema=1)):
                package = self.client.prepare(parse(metadata))
                package.close()
            download.assert_called_with('download/22', limit=len(data), binary=True, public=True)


def sample_preview(data):
    if set(data) != {'count'} or type(data['count']) is not int or not 1 <= data['count'] <= 10:
        raise ValueError('无效的次数')
    return f"次数 {data['count']}"


SAMPLE = b'{"kind":"sample","schema":1,"data":{"count":3}}'


def sample(data=SAMPLE, **changes):
    row = record(kind='sample', schema=1, category='插件', bytes=len(data), hash=sha256(data).hexdigest())
    return dict(row, **changes)


class TypedWorkTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.client = Client(folder=folder.name, previews={('sample', 1): sample_preview})

    def test_type_is_not_a_display_category(self):
        from src import workshop
        for row in (record(category='路线'), record(kind='plugin', schema=1)):
            item = parse(row)
            self.assertTrue(item.is_plugin)
            self.assertRaises(ValueError, self.client.preview, item)
        for fields in (dict(kind='plugin'), dict(schema=1), dict(kind='', schema=1),
                       dict(kind='plugin', schema=True), dict(kind='Plugin', schema=1)):
            self.assertRaises(ValueError, parse, record(**fields))
        with patch.object(self.client, 'request') as send:
            for row in (sample(), sample(kind='plugin', schema=2), sample(kind='route'), sample(schema=2)):
                item = parse(row)
                self.assertFalse(item.is_plugin)
                self.assertFalse(self.client.can_update(item, '1.0.0', '.'))
                self.assertRaises(ValueError, self.client.prepare, item)
                self.assertRaises(ValueError, workshop.prepare, item)
                if row != sample():
                    self.assertRaises(ValueError, self.client.preview, item)
            send.assert_not_called()

    def test_missing_handler_and_oversize_do_not_download(self):
        from src import workshop
        client = Client(folder=self.client.path.parent)
        with patch.object(client, 'request') as send:
            self.assertRaises(ValueError, client.preview, parse(sample()))
            send.assert_not_called()
        with patch.object(self.client, 'request') as send:
            self.assertRaises(ValueError, self.client.preview, parse(sample(bytes=workshop.LIMIT+1)))
            send.assert_not_called()

    def test_preview_is_strict_and_checks_digest(self):
        with patch.object(self.client, 'request', return_value=SAMPLE) as send:
            self.assertEqual(self.client.preview(parse(sample())), '次数 3')
            send.assert_called_once_with('download/22', limit=len(SAMPLE), binary=True, public=True)
            for change in (dict(hash='a'*64), dict(bytes=1), dict(minimum='999.0.0'), dict(status='pending')):
                self.assertRaises(ValueError, self.client.preview, parse(sample(**change)))
        for content in (b'PK\x03\x04', b'[]', SAMPLE.replace(b'sample', b'plugin'),
                        SAMPLE.replace(b':1', b':true'), SAMPLE.replace(b':1', b':2'),
                        SAMPLE.replace(b':3', b':NaN'), SAMPLE.replace(b':3', b':3,"count":2'),
                        SAMPLE.replace(b':3', b':3,"spend":true'), SAMPLE[:-1]+b',"tasks":[]}'):
            with self.subTest(content=content), patch.object(self.client, 'request', return_value=content):
                self.assertRaises(ValueError, self.client.preview, parse(sample(content)))

    @skipUnless(find_spec('ok') and find_spec('PySide6'), '需要桌面框架')
    def test_data_card_never_uses_installed_plugin_with_same_slug(self):
        import os
        from types import SimpleNamespace
        from unittest.mock import Mock
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        from ok.ui.qt.kit import Button, Dialog
        from PySide6.QtCore import Qt
        from src.workshop_page import build_page
        app = QApplication.instance() or QApplication([])
        manager = Mock(_busy=False)
        with (patch('ok.core.script_packager.scan_import_folders', return_value=[dict(file_name='helper')]),
              patch('ok.core.plugin_staging.pending_plugin_changes', return_value={}),
              patch.object(self.client, 'request', return_value=SAMPLE)):
            page = build_page(SimpleNamespace(plugin_tab=manager), client=self.client)
            self.addCleanup(page.deleteLater)
            page.show()
            app.processEvents()
            item = parse(sample())
            page.populate((item, parse(sample(schema=2, revision=23))), '测试')
            preview, unsupported = [card.findChild(Button) for _, card in page.rows[:2]]
            self.assertEqual(preview.text(), '预览')
            self.assertFalse(unsupported.isEnabled())
            page.install(item)
            manager._confirm_import.assert_not_called()
            preview.click()
            operation, done = manager._start_job.call_args.args

            def inspect(dialog):
                dialog.open()
                try:
                    self.assertEqual(dialog.message_label.text(), '次数 3')
                    self.assertEqual(dialog.message_label.textFormat(), Qt.TextFormat.PlainText)
                    self.assertTrue(dialog.message_label.isVisible())
                finally:
                    dialog.reject()

            with patch.object(Dialog, 'exec', inspect):
                done(operation())

            def choose_preview(dialog):
                dialog.open()
                next(b for b in dialog.findChildren(Button) if b.text() == '预览').click()

            page.search.setText('SP-18')
            page.find()
            lookup, show = manager._start_job.call_args.args
            with patch.object(self.client, 'request', return_value={'versions': [sample()]}), \
                    patch.object(Dialog, 'exec', choose_preview):
                show(lookup())
            self.assertEqual(manager._start_job.call_count, 3)
            self.assertEqual(manager._start_job.call_args.args[0](), '次数 3')
            manager._install_prepared.assert_not_called()
            page.close()
