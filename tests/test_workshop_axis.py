"""工坊战斗轴（#378）：校验、预览、另存与导出。只用临时目录和本机随机端口，不连接线上工坊。"""
from contextlib import contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib.util import find_spec
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest import SkipTest, TestCase, skipUnless
from unittest.mock import Mock, patch

from src import workshop_axis as wa, workshop_cloud as cloud
from src.daily_flow import axis
from tests.test_workshop_cloud import SAMPLE, record, sample, sample_preview

TEXT = """名称: 测试队
队伍: 灰姑娘, 汀思黎, 库拉蒂
[启动]
库拉蒂 技能, 绝技?
[循环]
灰姑娘 技能, 普攻 3秒
+汀思黎 绝技, 普攻 1.5秒
"""
AXIS = axis.parse(TEXT)
CONTENT = wa.export(AXIS)
HANDLERS = {(wa.KIND, wa.SCHEMA): wa.preview}
DESKTOP = find_spec('ok') and find_spec('PySide6')


def work(content=CONTENT, **changes):
    row = record(slug='test-axis', title='测试队', category='战斗轴', kind='axis', schema=1, id=31, revision=41,
                 bytes=len(content), hash=sha256(content).hexdigest())
    return dict(row, **changes)


def payload(text=TEXT):
    return {'text': text}


def finishes(test, job, seconds=5):
    """在后台线程里跑，超时就判失败，不让回归把整套测试卡住。"""
    from threading import Thread
    result = []
    worker = Thread(target=lambda: result.append(job()), daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        test.fail(f'{seconds} 秒内没有结束，可能又卡在找空名字的循环里')
    return result[0]


class ReadTests(TestCase):
    def test_old_work_opens_with_new_names_and_exports_unchanged(self):
        text = '名称: 练习\n队伍: 灰姑娘\n[循环]\n灰姑娘 奇袭, 长按技能 1秒, 长按普攻 2秒\n'
        found = wa.read(payload(text))
        shown = wa.preview(payload(text))
        for name in ('奇袭技', '技能长按', '蓄力'):
            self.assertIn(name, shown)
        self.assertEqual(json.loads(wa.export(found)), {'kind': 'axis', 'schema': 2, 'data': payload(text)})

    def test_export_and_read_back_the_same_axis(self):
        doc = json.loads(CONTENT.decode('utf8'))
        self.assertEqual(doc, {'kind': 'axis', 'schema': 1, 'data': {'text': axis.dump(AXIS)}})
        self.assertEqual(wa.read(doc['data']), AXIS)
        self.assertEqual(wa.export(wa.read(doc['data'])), CONTENT)

    def test_only_extended_axes_need_the_new_workshop_reader(self):
        from src import workshop_page
        folder = self.enterContext(TemporaryDirectory())
        old = cloud.Client(folder=folder, previews=HANDLERS)
        client = cloud.Client(folder=folder, previews=workshop_page.PREVIEWS)
        lines = ('技能', '技能{<b>等一下</b>}', '处决', '奇袭, 技能', '按住普攻, 等待 1秒, 松开普攻', '普攻 0.17秒',
                 '普攻 4下 1秒')
        for n, line in enumerate(lines):
            with self.subTest(line=line):
                store = axis.Store(Path(folder)/str(n)/'axes')
                found = axis.parse('队伍: 灰姑娘\n1 ' + line)
                content = wa.export(found)
                version = 1 if line == '技能' else 2
                self.assertEqual(json.loads(content)['schema'], version)
                item = cloud.parse(work(content, schema=version))
                self.assertEqual(old.supports_preview(item), version == 1)
                with patch.object(client, 'request', return_value=content):
                    preview = client.preview(item)
                    if '4下' in line:
                        self.assertIn('点左键 4 下', preview)
                        self.assertIn('普攻 4下 1秒', json.loads(content)['data']['text'])
                    if '按住普攻' in line:
                        self.assertIn('继续按住左键 1 秒', preview)
                        self.assertIn('松开左键', preview)
                    if '{' in line:
                        self.assertIn('备注：<b>等一下</b>', preview)
                    else:
                        self.assertNotIn('备注：', preview)
                    install = workshop_page.SAVERS[item.kind, item.schema][1]
                    name, _ = install(client.data(item), client.origin, item, store)
                    self.assertEqual(store.load(name).steps, found.steps)
        with self.assertRaisesRegex(ValueError, '备注'):
            wa.read(payload('队伍: 灰姑娘\n1 技能{' + '字'*21 + '}'))

    def test_counts_need_a_normal_attack_and_enough_time(self):
        for text in ('普攻 0下 1秒', '等待 3下 2秒', '普攻 2下', '普攻 2下 0.01秒', '普攻 1.2下 1秒'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                wa.read(payload('队伍: 灰姑娘\n1 '+text))
        found = axis.parse('队伍: 灰姑娘\n1 普攻 4下 1.05秒{起手}, 普攻 0.13秒')
        self.assertEqual([s.taps for s in found.loop], [0, 4, 0])
        self.assertEqual(wa.read(json.loads(wa.export(found))['data']), found)

    def test_rejects_wrong_shapes(self):
        for value in (None, [], 'text', {}, {'TEXT': TEXT}, {'text': TEXT, 'spend': True}, {'text': 3},
                      {'text': ''}, {'text': ' \n '}):
            with self.subTest(value=value):
                self.assertRaises(ValueError, wa.read, value)

    def test_rejects_hidden_characters_and_oversize(self):
        for text in (TEXT.replace('\n', '\r\n'), TEXT + '\t', TEXT + '\x00', TEXT.replace('测试队', '测试\u200b队'),
                     TEXT + '\x1b[31m', '\ufeff' + TEXT, TEXT + '\n' * wa.MAX_LINES, TEXT + '#' * wa.MAX_TEXT):
            with self.subTest(text=text[-12:]):
                self.assertRaises(ValueError, wa.read, payload(text))

    def test_only_complete_axes_are_accepted(self):
        for text in ('名称: 半成品\n队伍: 灰姑娘\n[启动]\n[循环]\n',      # 两段都空
                     '名称: 坏\n队伍: 灰姑娘\n灰姑娘 飞天\n',              # 不认识的动作
                     '名称: 坏\n灰姑娘 技能, 普攻 3秒\n',                  # 没写队伍
                     '名称: 坏\n队伍: 灰姑娘\n[爆发]\n灰姑娘 普攻 3秒\n'):  # 不认识的段落
            with self.subTest(text=text):
                with self.assertRaisesRegex(ValueError, '这条轴不能用'):
                    wa.read(payload(text))

    def test_limits(self):
        def loop(count):
            return '名称: 长\n队伍: 灰姑娘\n灰姑娘 ' + ', '.join(['普攻 1秒'] * count) + '\n'
        self.assertEqual(len(wa.read(payload(loop(wa.MAX_STEPS - 1))).steps), wa.MAX_STEPS)
        for text in (loop(wa.MAX_STEPS), TEXT.replace('测试队', '队' * (wa.MAX_NAME + 1)),
                     TEXT.replace('库拉蒂', '新' * (wa.MAX_MEMBER + 1))):
            with self.subTest(text=text[:20]):
                self.assertRaises(ValueError, wa.read, payload(text))

    def test_name_spaces_are_tidied(self):
        self.assertEqual(wa.read(payload(TEXT.replace('测试队', '测试   队 '))).name, '测试 队')

    def test_broken_axis_is_not_exported(self):
        self.assertRaises(ValueError, wa.export, axis.Axis('空的', ('灰姑娘',)))


class PreviewTests(TestCase):
    def test_preview_lists_team_and_steps_in_plain_text(self):
        text = wa.preview(payload())
        for part in ('战斗轴「测试队」', '1号 灰姑娘  2号 汀思黎  3号 库拉蒂', '启动（只打一遍） · 3 步',
                     '1. 按 3 · 换库拉蒂', '按 Q · 绝技（没亮就跳过）', '循环 · 6 步', '（紧跟上一步）', '不会开始战斗'):
            self.assertIn(part, text)
        self.assertNotIn('<', text)

    def test_comments_are_neither_shown_nor_kept(self):
        hidden = TEXT + '# 看不见的说明\n'
        self.assertNotIn('看不见', wa.preview(payload(hidden)))
        with TemporaryDirectory() as folder:
            store = axis.Store(Path(folder) / 'axes')
            name = wa.save(payload(hidden), store)
            saved = (Path(folder) / 'axes' / f'{name}.axis').read_text('utf-8')
        self.assertEqual(saved, axis.dump(AXIS))


class SaveTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / 'axes'
        self.store = axis.Store(self.folder)

    def test_saves_a_new_axis_without_switching(self):
        mine = axis.replace(AXIS, name='常用队')
        self.store.save(mine)
        self.store.use('常用队')
        self.assertEqual(wa.save(payload(), self.store), '测试队')
        self.assertEqual(self.store.names(), ['常用队', '测试队'])
        self.assertEqual(self.store.using(), '常用队')
        self.assertEqual(self.store.load('测试队'), AXIS)
        self.assertEqual(self.store.load('常用队'), mine)

    def test_same_name_gets_a_number_and_nothing_is_overwritten(self):
        own = axis.parse(TEXT.replace('普攻 3秒', '普攻 5秒'))
        self.store.save(own)
        self.assertEqual(wa.save(payload(), self.store), '测试队 2')
        self.assertEqual(wa.save(payload(), self.store), '测试队 3')
        self.assertEqual(self.store.load('测试队'), own)
        self.assertEqual(self.store.load('测试队 2'), axis.replace(AXIS, name='测试队 2'))

    def test_current_axis_is_kept_even_without_a_record(self):
        # 没有「正在使用」记录时，打轴页取排在第一的那条；新存的「测试队」排在「甲队」前面。
        self.store.save(axis.replace(AXIS, name='甲队'))
        self.assertEqual(self.store.using(), '甲队')
        wa.save(payload(), self.store)
        self.assertEqual(self.store.using(), '甲队')
        self.assertEqual((self.folder / self.store.USING).read_text('utf-8'), '甲队')

    def test_first_axis_needs_no_record(self):
        self.assertEqual(wa.save(payload(), self.store), '测试队')
        self.assertEqual(self.store.using(), '测试队')
        self.assertFalse((self.folder / self.store.USING).exists())

    def test_longest_name_saved_again_gets_a_number(self):
        """#431 审查：恰好 40 字的同名另存，序号不能被文件名截掉，否则会一直撞上同一个文件。"""
        longest = '长' * wa.MAX_NAME
        text = TEXT.replace('测试队', longest)
        mine = axis.replace(AXIS, name='常用队')
        self.store.save(mine)
        self.store.use('常用队')
        names = [finishes(self, lambda: wa.save(payload(text), self.store)) for _ in range(3)]
        self.assertEqual(names, [longest, '长' * 38 + ' 2', '长' * 38 + ' 3'])
        self.assertEqual(sorted(self.store.names()), sorted(['常用队', *names]))
        self.assertEqual(self.store.load(longest), axis.parse(text))  # 第一条没被覆盖
        self.assertEqual(self.store.load('常用队'), mine)
        self.assertEqual(self.store.using(), '常用队')

    def test_free_name_ends_for_long_names(self):
        """打轴页改名和新建也用 free：比 40 字更长、前 40 字相同的名字，序号到两位数也能找到空名字。"""
        name = '名' * (axis.Store.LONGEST + 5)
        stems = []
        for _ in range(12):
            found = finishes(self, lambda: self.store.free(name))
            stems.append(self.store.save(axis.replace(AXIS, name=found)))
        self.assertEqual(len(set(stems)), 12)
        self.assertTrue(all(len(stem) <= axis.Store.LONGEST for stem in stems))
        self.assertEqual(stems[:3], ['名' * 40, '名' * 38 + ' 2', '名' * 38 + ' 3'])
        self.assertEqual(stems[-1], '名' * 37 + ' 12')
        self.assertEqual(self.store.free('测试队'), '测试队')  # 短名字照旧
        self.store.save(AXIS)
        self.assertEqual(self.store.free('测试队'), '测试队 2')

    def test_choice_not_recorded_means_nothing_saved(self):
        """#431 jie200598：只有「甲队」、没有「正在使用」记录时，新存的「测试队」会排到前面。
        记不下原来的选择就不存新轴：原轴内容、轴列表和正在使用的轴都不变。"""
        mine = axis.replace(AXIS, name='甲队')
        self.store.save(mine)
        with patch.object(self.store, 'use', side_effect=OSError('拒绝访问')):
            self.assertRaises(OSError, wa.save, payload(), self.store)
        self.assertEqual(self.store.names(), ['甲队'])
        self.assertEqual(self.store.load('甲队'), mine)
        self.assertEqual(self.store.using(), '甲队')

    def test_half_written_axis_is_removed(self):
        """新轴写到一半失败时，删掉这次新建的文件，原来的一切不变。"""
        mine = axis.replace(AXIS, name='甲队')
        self.store.save(mine)

        def broken(new):
            self.store._file(new.name).write_text('名称: 写了一半', 'utf-8')
            raise OSError('磁盘已满')
        with patch.object(self.store, 'save', side_effect=broken):
            self.assertRaises(OSError, wa.save, payload(), self.store)
        self.assertEqual(self.store.names(), ['甲队'])
        self.assertEqual(self.store.load('甲队'), mine)
        self.assertEqual(self.store.using(), '甲队')

    def test_name_of_only_dots_is_refused(self):
        for name in ('...', '. .', ' . '):
            with self.subTest(name=name):
                self.assertRaises(ValueError, wa.read, payload(TEXT.replace('测试队', name)))

    def test_bad_data_writes_nothing(self):
        for value in ({'text': '名称: 坏\n'}, {'text': TEXT, 'extra': 1}, {'text': TEXT + '\x00'}):
            with self.subTest(value=value):
                self.assertRaises(ValueError, wa.save, value, self.store)
        self.assertFalse(self.folder.exists())


@contextmanager
def service():
    """新服务：带能力头才能看到和下载战斗轴。另有待审核和摘要被改过的两件。"""
    tampered = CONTENT.replace('测试队'.encode(), '别的队'.encode())
    published = work()
    pending = work(id=32, revision=42, status='pending')
    changed = work(id=33, revision=43)  # 目录里的摘要对应 CONTENT，下载到的却是改过的内容

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            typed = self.headers.get('X-Workshop-Types') == '1'
            paths = {'/api/v1/works?tab=all': {'items': [published, changed] if typed else []}}
            if typed:
                paths.update({'/api/v1/works/31': {'versions': [published]},
                              '/api/v1/works/32': {'versions': [pending]},
                              '/api/v1/download/41': CONTENT, '/api/v1/download/43': tampered})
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
            yield f'http://127.0.0.1:{server.server_port}', pending, published
        finally:
            server.shutdown()
            worker.join()


@skipUnless(find_spec('requests'), '需要 requests')
class ServiceTests(TestCase):
    def test_old_and_new_clients(self):
        import requests
        with (service() as (origin, pending, published), TemporaryDirectory() as folder, requests.Session() as session,
              patch.object(cloud, 'LOCAL', origin), patch.object(requests, 'request', session.request)):
            session.trust_env = False
            api = origin + '/api/v1/'
            # 旧客户端不带能力头：目录里没有，分享码和下载地址也拿不到。
            old = {'X-Workshop': '1'}
            self.assertEqual(session.get(api + 'works?tab=all', headers=old, timeout=3).json()['items'], [])
            for path in ('works/31', 'download/41'):
                self.assertEqual(session.get(api + path, headers=old, timeout=3).status_code, 404)

            client = cloud.Client(origin, folder, previews=HANDLERS)
            (item, changed), _ = client.listing()
            self.assertEqual(client.by_code(31), item)
            self.assertTrue(client.supports_preview(item))
            self.assertEqual(client.preview(item), wa.preview(payload(axis.dump(AXIS))))
            self.assertRaises(ValueError, client.prepare, item)  # 不交给插件安装器
            store = axis.Store(Path(folder) / 'axes')
            from src.workshop_installed import download

            def install():
                return wa.install(download(client, item), origin, item, store)

            first = install()
            self.assertEqual(first[0], '测试队')
            self.assertEqual(install(), first)
            self.assertEqual(store.load('测试队'), AXIS)
            published['hash'] = 'a'*64
            self.assertRaisesRegex(ValueError, '变化', install)
            published['status'] = 'withdrawn'
            self.assertRaisesRegex(ValueError, '公开', install)

            # 摘要不符、未审核的都拿不到，也就存不下来。
            self.assertRaisesRegex(ValueError, '摘要', client.data, changed)
            self.assertRaisesRegex(ValueError, '公开', client.by_code, 32)
            with patch.object(client, 'request') as send:
                self.assertRaises(ValueError, client.data, cloud.parse(pending))
                send.assert_not_called()
            self.assertEqual(store.names(), ['测试队'])

            # 认得类型、但没有登记战斗轴的桌面端：只显示「暂不支持」，不下载。
            unaware = cloud.Client(origin, folder, previews={('sample', 1): sample_preview})
            self.assertFalse(unaware.supports_preview(item))
            with patch.object(unaware, 'request') as send:
                self.assertRaises(ValueError, unaware.preview, item)
                self.assertRaises(ValueError, unaware.data, item)
                send.assert_not_called()

    def test_data_keeps_preview_checks(self):
        client = cloud.Client(folder=self.enterContext(TemporaryDirectory()), previews=HANDLERS)
        for content in (CONTENT.replace(b'"axis"', b'"sample"'), CONTENT.replace(b':1,', b':2,'),
                        CONTENT[:-1] + b',"run":"x"}', b'[]'):
            with self.subTest(content=content[:30]), patch.object(client, 'request', return_value=content):
                self.assertRaises(ValueError, client.data, cloud.parse(work(content)))


class ProblemTests(TestCase):
    """失败原因只用固定说法：每种错误给出对应的一句，不回显投稿里的文字。"""

    def test_each_failure_gets_its_own_reason(self):
        from src import workshop_page as page
        cases = [(ValueError('作品大小或摘要错误'), page.CHANGED), (ValueError('响应超过限制'), page.CHANGED),
                 (ValueError('该版本不可下载'), page.UNAVAILABLE),
                 (ValueError('未找到公开作品'), page.UNAVAILABLE), (ValueError('未找到作品'), page.MISSING),
                 (ValueError('请求未完成，请检查登录状态或刷新目录'), page.MISSING),
                 (ValueError('不支持该作品类型或格式版本'), page.UNSUPPORTED),
                 (ValueError('数据格式与目录不一致'), page.MALFORMED),
                 (ValueError('这条轴不能用：第 3 行：不认识的动作「<a href="x">点我</a>」'), page.MALFORMED),
                 (json.JSONDecodeError('Expecting value', '', 0), page.MALFORMED),
                 (ConnectionError('Max retries exceeded with url: http://127.0.0.1:8787'), page.OFFLINE),
                 (TimeoutError(), page.OFFLINE)]
        for error, reason in cases:
            with self.subTest(error=error):
                self.assertEqual(page.data_problem(error), reason)

        def broken(error):
            def run():
                raise error
            return run
        with self.assertRaisesRegex(ValueError, f'^{page.MALFORMED}$'):
            page.explained(broken(ValueError('这条轴不能用：<b>坏</b>')))
        with self.assertRaisesRegex(ValueError, f'^{page.OFFLINE}$'):
            page.explained(broken(OSError('网络断开')))
        with self.assertRaisesRegex(ValueError, f'^{page.UNWRITABLE}$'):
            page.explained(broken(PermissionError('拒绝访问')), writing=True)
        with self.assertRaisesRegex(ValueError, f'^{page.MALFORMED}$'):
            page.explained(broken(ValueError('战斗轴只能有 text 一项')), writing=True)
        self.assertEqual(page.explained(lambda: 3), 3)


@skipUnless(DESKTOP, '需要桌面框架')
class PageTests(TestCase):
    def setUp(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        self.app = QApplication.instance() or QApplication([])
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.store = axis.Store(self.folder / 'axes')

    def test_workshop_saves_only_after_confirming(self):
        from ok.ui.qt.kit import Button, Dialog
        from src import workshop_page
        client = cloud.Client(folder=self.folder, previews=workshop_page.PREVIEWS)
        manager = Mock(_busy=False)
        self.store.save(axis.replace(AXIS, name='常用队'))
        self.store.use('常用队')
        with (patch('ok.core.script_packager.scan_import_folders', return_value=[]),
              patch('ok.core.plugin_staging.pending_plugin_changes', return_value={}),
              patch.object(wa.data, 'Store', lambda: self.store),
              patch.object(client, 'by_code', return_value=cloud.parse(work())),
              patch.object(client, 'request', return_value=CONTENT)):
            page = workshop_page.build_page(SimpleNamespace(plugin_tab=manager), client=client)
            self.addCleanup(page.deleteLater)
            page.show()
            self.app.processEvents()
            page.populate((cloud.parse(work()), cloud.parse(sample())), '测试')
            buttons = [card.findChild(Button) for _, card in page.rows[:2]]  # 后面是随包的示例插件
            self.assertEqual([b.text() for b in buttons], ['预览', '暂不支持'])
            seen = []

            def answer(choice):
                def run(dialog):
                    dialog.open()
                    seen.append((dialog.message_label.text(), [b.text() for b in dialog.findChildren(Button)]))
                    dialog.reject()
                    return choice
                return run

            for choice in (False, True):
                buttons[0].click()
                operation, show = manager._start_job.call_args.args
                with patch.object(Dialog, 'exec', answer(choice)):
                    show(operation())
            text, labels = seen[0]
            self.assertIn(wa.preview(payload(axis.dump(AXIS))).replace('\n', '<br>'), text)
            self.assertIn('安装到打轴', labels)
            self.assertIn('关闭', labels)
            # 取消时只预览了一次；确认后才另起一个任务去安装。
            self.assertEqual(manager._start_job.call_count, 3)
            self.assertEqual(self.store.names(), ['常用队'])
            save, done = manager._start_job.call_args.args
            done(save())
            self.assertEqual(self.store.names(), ['常用队', '测试队'])
            self.assertEqual(self.store.using(), '常用队')
            self.assertIn('已安装「测试队」', page.info.text())
            manager._install_prepared.assert_not_called()
            manager._confirm_import.assert_not_called()
            page.close()

    def test_failures_pop_up_and_save_nothing(self):
        from ok.ui.qt.kit import Button, Dialog
        from src import workshop_page
        client = cloud.Client(folder=self.folder, previews=workshop_page.PREVIEWS)
        manager = Mock(_busy=False)
        tampered = CONTENT.replace('测试队'.encode(), '别的队'.encode())
        with (patch('ok.core.script_packager.scan_import_folders', return_value=[]),
              patch('ok.core.plugin_staging.pending_plugin_changes', return_value={}),
              patch('ok.ui.qt.kit.show_toast') as toast,
              patch.object(client, 'by_code', return_value=cloud.parse(work())),
              patch.object(wa.data, 'Store', lambda: self.store)):
            page = workshop_page.build_page(SimpleNamespace(plugin_tab=manager), client=client)
            self.addCleanup(page.deleteLater)
            page.populate((cloud.parse(work()),), '测试')
            button = page.rows[0][1].findChild(Button)

            def fail(job, content):
                """像任务框架那样运行：失败时只把异常文字交给 on_error。"""
                with patch.object(client, 'request', return_value=content), self.assertRaises(ValueError) as raised:
                    job()
                manager._start_job.call_args.kwargs['on_error'](str(raised.exception))

            # 预览时下载到的内容与摘要不符：弹出提示写明原因，状态行也写明。
            button.click()
            fail(manager._start_job.call_args.args[0], tampered)
            self.assertEqual(toast.call_args.args[1], workshop_page.CHANGED)
            self.assertEqual(toast.call_args.kwargs['title'], '无法预览')
            self.assertEqual(toast.call_args.kwargs['tone'], 'danger')
            self.assertEqual(page.info.text(), '无法预览：' + workshop_page.CHANGED)
            self.assertFalse(page.running)
            # 预览通过、点了安装，但重新下载时内容变了：同样弹出提示，什么也不存。
            button.click()
            operation, show = manager._start_job.call_args.args
            with patch.object(client, 'request', return_value=CONTENT), patch.object(Dialog, 'exec', lambda _: True):
                show(operation())
            fail(manager._start_job.call_args.args[0], tampered)
            self.assertEqual(toast.call_args.kwargs['title'], '没有安装')
            self.assertEqual(toast.call_args.args[1], workshop_page.CHANGED + '已有的轴没有改动。')
            self.assertEqual(toast.call_count, 2)
            self.assertFalse(self.folder.joinpath('axes').exists())
            # 写文件失败不能说成网络问题。
            button.click()
            operation, show = manager._start_job.call_args.args
            with patch.object(client, 'request', return_value=CONTENT), patch.object(Dialog, 'exec', lambda _: True):
                show(operation())
            with patch.object(type(self.store), 'save', side_effect=PermissionError('拒绝访问')):
                fail(manager._start_job.call_args.args[0], CONTENT)
            self.assertEqual(toast.call_args.args[1], workshop_page.UNWRITABLE + '已有的轴没有改动。')
            page.close()

    def test_sample_without_saver_stays_preview_only(self):
        from ok.ui.qt.kit import Button, Dialog
        from src import workshop_page
        client = cloud.Client(folder=self.folder, previews={('sample', 1): sample_preview})
        manager = Mock(_busy=False)
        with (patch('ok.core.script_packager.scan_import_folders', return_value=[]),
              patch('ok.core.plugin_staging.pending_plugin_changes', return_value={}),
              patch.object(client, 'request', return_value=SAMPLE)):
            page = workshop_page.build_page(SimpleNamespace(plugin_tab=manager), client=client)
            self.addCleanup(page.deleteLater)
            page.populate((cloud.parse(sample()),), '测试')
            page.rows[0][1].findChild(Button).click()
            operation, show = manager._start_job.call_args.args
            labels = []

            def run(dialog):
                dialog.open()
                labels.extend(b.text() for b in dialog.findChildren(Button) if b.isVisible())
                dialog.reject()
                return True
            with patch.object(Dialog, 'exec', run):
                show(operation())
            self.assertNotIn('安装到打轴', labels)
            self.assertEqual(manager._start_job.call_count, 1)
            page.close()

    def test_default_client_knows_axis(self):
        from src import workshop_page
        self.assertIs(workshop_page.PREVIEWS[wa.KIND, wa.SCHEMA], wa.preview)
        self.assertIs(workshop_page.SAVERS[wa.KIND, wa.SCHEMA][1], wa.install)

    def test_lazy_client_still_registers_axis(self):
        """#430 改成页面第一次显示时才建客户端：建出来的仍要登记战斗轴，预览按钮可用。"""
        from ok.ui.qt.kit import Button
        from src import workshop_page
        made = []

        def create(*args, **kwargs):
            made.append(kwargs)
            return cloud.Client(*args, folder=self.folder, **kwargs)
        with (patch('ok.core.script_packager.scan_import_folders', return_value=[]),
              patch('ok.core.plugin_staging.pending_plugin_changes', return_value={}),
              patch.object(workshop_page, 'Client', create)):
            page = workshop_page.build_page(SimpleNamespace(plugin_tab=Mock(_busy=False)))
            self.addCleanup(page.deleteLater)
            self.assertEqual(made, [])  # 还没显示，不建客户端
            page.show()
            self.app.processEvents()
            self.assertEqual(made, [{'previews': workshop_page.PREVIEWS}])
            page.populate((cloud.parse(work()),), '测试')
            button = page.rows[0][1].findChild(Button)
            self.assertEqual((button.text(), button.isEnabled()), ('预览', True))
            page.close()

    def test_axis_page_lists_saved_axis_when_shown_again(self):
        from src import axis_page
        mine = axis.replace(AXIS, name='常用队')
        self.store.save(mine)
        self.store.use('常用队')
        page = axis_page.build_page(self.store)
        self.addCleanup(page.deleteLater)
        page.show()
        self.app.processEvents()
        page.hide()
        wa.save(payload(), self.store)
        page.show()
        self.app.processEvents()
        self.assertEqual([page.names.itemText(i) for i in range(page.names.count())], ['常用队', '测试队'])
        self.assertEqual(page.names.currentText(), '常用队')
        self.assertEqual(page.axis, mine)
        page.close()
