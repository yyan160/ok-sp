"""仅绑定本机随机端口的工坊契约测试，不连接线上工坊。"""
from contextlib import contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib.util import find_spec
from io import BytesIO
import json
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import SkipTest, TestCase, skipUnless
from unittest.mock import patch
from zipfile import ZipFile

from src import workshop_cloud as cloud
from tests.test_workshop_cloud import SAMPLE, record, sample, sample_preview


def plugin_zip():
    buf = BytesIO()
    with ZipFile(buf, 'w') as archive:
        archive.writestr('manifest.json', json.dumps(dict(file_name='helper', script_name='Helper',
                         version='1.2.0', tasks=[], custom_tabs=[['page', 'Page']])))
        archive.writestr('page.py', 'raise AssertionError("must not import")')
    return buf.getvalue()


@contextmanager
def service(modern, extra=None):
    plugin = plugin_zip()
    metadata = dict(kind='plugin', schema=1) if modern else {}
    legacy = record(id=17, revision=21, bytes=len(plugin), hash=sha256(plugin).hexdigest(), **metadata)
    data = sample(slug='counter')

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            typed = modern and self.headers.get('X-Workshop-Types') == '1'
            paths = {
                '/api/v1/works?tab=all': {'items': [legacy, data] if typed else [legacy]},
                '/api/v1/works/17': {'versions': [legacy]},
                '/api/v1/download/21': plugin,
            }
            if typed:
                paths.update(extra or {})
                paths['/api/v1/works/18'] = {'versions': [data]}
                paths['/api/v1/download/22'] = SAMPLE
            if self.path not in paths:
                self.send_error(404)
                return
            content = paths[self.path]
            body = content if isinstance(content, bytes) else json.dumps(content).encode()
            self.send_response(200)
            self.send_header('Vary', 'X-Workshop-Types')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    try:
        server = HTTPServer(('127.0.0.1', 0), Handler)
    except PermissionError:
        raise SkipTest('当前环境不允许打开本机端口') from None
    with server:
        worker = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            worker.join()


@skipUnless(find_spec('requests'), '需要 requests')
class WorkshopHTTPTests(TestCase):
    def test_old_and_new_services(self):
        import requests
        for modern in (False, True):
            with (self.subTest(modern=modern), service(modern) as origin, TemporaryDirectory() as folder,
                  requests.Session() as session, patch.object(cloud, 'LOCAL', origin)):
                session.trust_env = False
                # 旧端仅带原来的 X-Workshop 头，不能从目录、分享码或下载地址拿到纯数据。
                session.headers['X-Workshop'] = '1'
                api = origin + '/api/v1/'
                items = session.get(api+'works?tab=all', timeout=3).json()['items']
                self.assertEqual([row['id'] for row in items], [17])
                self.assertEqual(session.get(api+'works/17', timeout=3).json()['versions'], items)
                self.assertEqual(session.get(api+'works/18', timeout=3).status_code, 404)
                self.assertEqual(session.get(api+'download/22', timeout=3).status_code, 404)
                self.assertEqual(sha256(session.get(api+'download/21', timeout=3).content).hexdigest(),
                                 items[0]['hash'])
                client = cloud.Client(origin, folder, previews={('sample', 1): sample_preview})
                with patch.object(requests, 'request', session.request):
                    works, _ = client.listing()
                    self.assertEqual([w.number for w in works], [17, 18] if modern else [17])
                    for work in works:
                        self.assertEqual(work, client.by_code(work.number))
                    self.assertTrue(works[0].is_plugin)
                    if find_spec('ok') and find_spec('PySide6'):
                        client.prepare(works[0]).close()
                    if modern:
                        self.assertEqual(client.preview(works[1]), '次数 3')
                        self.assertRaises(ValueError, client.prepare, works[1])
                    else:
                        self.assertRaises(ValueError, client.by_code, 18)
