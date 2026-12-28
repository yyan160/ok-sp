"""工坊已安装。用临时目录、模拟请求和本机随机端口检查。"""
from dataclasses import replace
from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch

from src import axis_local, workshop_axis as wa, workshop_cloud as cloud, workshop_installed as records
from src import workshop_library as library
from src.daily_flow import axis
from tests.test_workshop_axis import AXIS, CONTENT, HANDLERS, TEXT, work
from tests.test_workshop_http import service
from tests.test_workshop_install import Local

V2 = axis.parse(TEXT.replace('3秒', '5秒'))
EDIT = axis.parse(TEXT.replace('3秒', '4秒').replace('绝技?', '').replace('1.5秒', '1.5秒, 闪避'))


class Library(Local):
    def setUp(self):
        super().setUp()
        self.paths = {'works/31': {'versions': [self.row]}, 'download/41': CONTENT}
        self.versions = self.paths['works/31']['versions']
        self.client.request = lambda endpoint, **_: self.paths[endpoint]

    def offer(self, n=2):
        content = wa.export(V2)
        self.versions.insert(0, work(content, version=f'{n}.0.0', revision=40+n))
        self.paths[f'download/{40+n}'] = content

    def check(self):
        item, = library.check(self.client, axis.Store(self.store.folder))
        return item

    def change(self, item, action='更新', keep=False):
        return library.prepare(self.client, item, action, self.store, keep=keep)()

    def cycle(self, http=None):
        name, local_id = self.install()
        self.assertIn('已是最新版', self.check().state)
        mine = replace(EDIT, name='我的常用队')
        axis_local.edit(self.store, mine, name)
        self.store.delete(name)
        self.store.use(mine.name)
        self.offer()
        if http is not None:
            http['/api/v1/download/42'] = self.paths['download/42']
        item = self.check()
        self.assertTrue(item.update)
        self.assertIn('本地改过', item.state)
        for text in ('删掉', '新增', '改成', '绝技', '闪避', '4 秒', mine.name):
            self.assertIn(text, item.differences)
        before = self.files()
        self.assertRaisesRegex(records.RecordError, '副本', self.change, item)
        self.assertEqual(before, self.files())
        self.change(item, keep=True)
        copy = mine.name+' 副本'
        self.assertEqual(self.store.load(copy), replace(mine, name=copy))
        self.assertEqual(axis_local.identity(self.store.folder / (copy+'.axis')), '')
        self.assertEqual(self.store.load(mine.name), replace(V2, name=mine.name))
        self.assertEqual(axis_local.selected(self.store), mine.name)
        item = self.check()
        self.assertEqual(item.row.local_id, local_id)
        self.assertFalse(item.differences)
        self.assertFalse(item.update)
        self.change(item, '回退')
        self.assertEqual(self.store.load(mine.name), replace(AXIS, name=mine.name))
        self.assertEqual(axis_local.selected(self.store), mine.name)
        item = self.check()
        self.assertTrue(item.update)
        self.assertIsNone(item.previous)
        self.assertEqual(item.row.local_id, local_id)
        self.assertIn(copy, self.change(item, '卸载'))
        self.assertEqual(self.store.names(), [copy])
        self.assertEqual(axis_local.selected(self.store), copy)
        self.assertEqual(library.check(self.client, self.store), [])

    def test_update_and_rollback_after_the_chosen_axis_disappears(self):
        self.install()
        self.offer()
        for action, expected in [('更新', '自己的轴'), ('回退', '')]:
            self.store.save(replace(AXIS, name='旧轴'))
            self.store.use('旧轴')
            self.store.delete('旧轴')
            if expected:
                self.store.save(replace(AXIS, name=expected))
            self.change(self.check(), action)
            self.assertEqual(axis_local.selected(axis.Store(self.store.folder)), expected)
            self.assertEqual((self.store.folder / self.store.USING).read_text('utf-8'), expected)
            if expected:
                self.store.delete(expected)

    def test_uninstall_never_selects_another_workshop_copy(self):
        first, _ = self.install()
        self.client.origin = 'https://two.example'
        for expected in ('', '自己的轴'):
            if expected:
                self.store.save(replace(AXIS, name=expected))
            second, _ = self.install()
            self.store.use(second)
            item = next(e for e in library.check(self.client, self.store) if e.name == second)
            self.assertIn(expected or '没有选用', self.change(item, '卸载'))
            self.assertIn(first, self.store.names())
            self.assertEqual(axis_local.selected(axis.Store(self.store.folder)), expected)

    def test_fake_cycle(self):
        self.cycle()

    @skipUnless(find_spec('requests'), '需要 requests')
    def test_http_cycle(self):
        import requests
        paths = {'/api/v1/'+k: v for k, v in self.paths.items()}
        with (service(True, paths) as origin, requests.Session() as session, patch.object(cloud, 'LOCAL', origin),
              patch.object(requests, 'request', session.request)):
            session.trust_env = False
            self.client = cloud.Client(origin, self.root, previews=HANDLERS)
            self.cycle(paths)

    def test_withdrawn_download_and_offline_after_restart(self):
        self.install()
        self.offer()
        item = self.check()
        self.paths['download/42'] = CONTENT
        self.assertRaisesRegex(ValueError, '摘要', self.change, item)
        self.paths['download/42'] = wa.export(V2)
        def withdraw(_):
            self.versions[0]['status'] = 'withdrawn'
            return {'text': axis.dump(V2)}
        with patch.object(self.client, 'data', withdraw):
            self.assertRaisesRegex(records.RecordError, '变化', self.change, item)
        self.assertFalse(self.check().update)
        self.versions[0]['status'] = 'published'
        self.versions[1]['status'] = 'withdrawn'
        self.assertTrue(self.check().withdrawn)
        self.client = cloud.Client(self.client.origin, self.root, previews=HANDLERS)
        with patch.object(self.client, 'request', side_effect=ConnectionError):
            cached = self.check()
            self.assertTrue(cached.withdrawn and cached.update)
            self.assertIn('上次结果', cached.state)
            self.assertRaises(records.RecordError, self.change, cached)
        self.assertEqual(self.store.load(AXIS.name), AXIS)

    def test_rollback_skips_withdrawn_and_corrupt_history(self):
        self.install()
        for n in range(2, 6):
            self.offer(n)
            self.change(self.check())
        item = self.check()
        self.assertEqual(len(item.row.history), 3)
        self.assertEqual(item.previous.version, '4.0.0')
        self.versions[1]['status'] = 'withdrawn'
        self.assertRaises(records.RecordError, self.change, item, '回退')
        self.assertEqual(self.check().previous.version, '3.0.0')
        rows = json.loads(self.path.read_bytes())
        rows[0]['history'][1]['original'] += '坏'
        self.path.write_text(json.dumps(rows), 'utf-8')
        self.change(self.check(), '回退')
        self.assertEqual(self.check().row.version, '2.0.0')
        with patch.object(self.client, 'request', side_effect=cloud.NotFound):
            item = self.check()
            self.assertTrue(item.withdrawn)
            self.assertFalse(item.update or item.previous)

    def test_two_services_same_name_private_axes_and_missing_copy(self):
        self.store.save(AXIS)
        self.store.use(AXIS.name)
        first, _ = self.install()
        self.client.origin = 'https://two.example'
        second, _ = self.install()
        self.offer()
        current, other = library.check(self.client, self.store)
        self.assertEqual((current.name, other.name), (second, first))
        self.assertIn('原工坊', other.state)
        self.assertRaises(records.RecordError, self.change, other)
        self.change(current)
        self.store.delete(second)
        self.store.save(replace(EDIT, name=second))
        missing = next(e for e in library.check(self.client, self.store) if not e.name)
        self.assertIn('找不到', missing.state)
        self.change(missing, '卸载')
        self.assertEqual(self.store.load(second).loop, EDIT.loop)
        self.assertEqual(self.store.load(first).loop, AXIS.loop)
        self.change(other, '卸载')
        self.assertEqual(axis_local.selected(self.store), AXIS.name)
        self.assertEqual(self.store.load(AXIS.name), AXIS)

    def test_older_record_still_gets_a_clean_backup(self):
        self.install()
        raw = json.loads(self.path.read_bytes())
        for field in ('original', 'history'):
            raw[0].pop(field)
        self.path.write_text(json.dumps(raw))
        self.offer()
        self.change(self.check())
        self.change(self.check(), '回退')
        self.assertEqual(self.store.load(AXIS.name), AXIS)

    def test_rollback_restores_the_file_byte_for_byte(self):
        name, local_id = self.install()
        path = self.store.folder / (name+'.axis')
        original = path.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
        path.write_bytes(original)
        row = records.Record.create(self.client.origin, self.item, local_id, original)
        records.save(self.path, [row])
        self.offer()
        self.change(self.check())
        item = self.check()
        with patch.object(self.client, 'data') as download:
            self.change(item, '回退')
            download.assert_not_called()
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(records.load(self.path), [row])

    def test_old_record_with_edits_uses_only_verified_original(self):
        name, _ = self.install()
        row, = records.load(self.path)
        records.save(self.path, [replace(row, original='')])
        axis_local.edit(self.store, EDIT, name)
        self.offer()
        with patch.object(self.client, 'data') as download:
            item = self.check()
            download.assert_not_called()
        self.paths['download/41'] = wa.export(V2)
        self.assertIn('无法逐格对照', library.compare(self.client, item, self.store).differences)
        self.paths['download/41'] = CONTENT
        item = library.compare(self.client, item, self.store)
        self.assertIn('新增', item.differences)
        self.change(item, keep=True)
        self.change(self.check(), '回退')
        self.assertEqual(self.store.load(name), AXIS)
        self.assertEqual(self.store.load(name+' 副本').loop, EDIT.loop)

    def test_changed_schema_invalidates_the_offer_and_the_backup(self):
        self.install()
        self.offer()
        item = self.check()
        with patch.dict(self.versions[0], schema=2), patch.object(self.client, 'data') as download:
            self.assertRaises(records.RecordError, self.change, item)
            download.assert_not_called()
        self.change(item)
        item = self.check()
        with patch.dict(self.versions[1], schema=2):
            self.assertRaises(records.RecordError, self.change, item, '回退')
            self.assertIsNone(self.check().previous)

    def test_an_update_may_add_notes_and_the_new_moves(self):
        """作者加了备注和处决，格式从 1 变成 2。照样提示更新，也能回退到没有备注的旧版。"""
        name, _ = self.install()
        fancy = replace(AXIS, loop=(*AXIS.loop[:1], replace(AXIS.loop[1], note='等黄圈'), *AXIS.loop[2:], axis.make('finish')))
        content = wa.export(fancy)
        self.assertEqual(json.loads(content)['schema'], 2)
        self.versions.insert(0, work(content, version='2.0.0', revision=42, schema=2))
        self.paths['download/42'] = content
        item = self.check()
        self.assertTrue(item.update)
        self.change(item)
        self.assertEqual(self.store.load(name), replace(fancy, name=name))
        item = self.check()
        self.assertEqual((item.row.schema, item.update, item.previous.schema), (2, False, 1))
        self.change(item, '回退')
        self.assertEqual(self.store.load(name), replace(AXIS, name=name))
        item = self.check()
        self.assertEqual((item.row.schema, item.update), (1, True))

    def test_work_code_schema_and_release_must_match(self):
        name, _ = self.install()
        self.offer()
        item = self.check()
        for fields in (dict(id=32), dict(slug='other'), dict(kind='plugin'), dict(schema=3),
                       dict(revision=41), dict(minimum='99.0.0'), dict(hash='b'*64), dict(status='pending')):
            with self.subTest(fields=fields), patch.dict(self.versions[0], fields):
                self.assertRaises(ValueError, self.change, item)
        self.assertEqual(self.store.load(name), AXIS)
        self.assertEqual(records.load(self.path), [item.row])

    def test_permissions_progress_and_pending_files_are_untouched(self):
        self.install()
        unrelated = [self.root/'progress', self.path.parent/'auth.bin', self.path.parent/'pending'/'action']
        for path in unrelated:
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b'keep')
        self.change(self.check(), '卸载')
        for path in unrelated:
            self.assertEqual(path.read_bytes(), b'keep')
        self.assertEqual(axis_local.selected(self.store), '')

    def test_rollback_and_remove_also_protect_a_local_edit(self):
        name, _ = self.install()
        self.offer()
        self.change(self.check())
        axis_local.edit(self.store, EDIT, name)
        entry = self.check()
        before = self.files()
        for action in ('回退', '卸载'):
            self.assertRaises(records.RecordError, self.change, entry, action)
            self.assertEqual(self.files(), before)
        self.change(entry, '回退', True)
        self.assertEqual(self.store.load(name), AXIS)
        self.assertEqual(self.store.load(name+' 副本').loop, EDIT.loop)

    def test_changed_after_confirmation_and_started_during_download(self):
        name, local_id = self.install()
        self.offer()
        item = self.check()
        with patch.object(axis_local, 'playing', local_id):
            self.assertRaisesRegex(records.RecordError, '本场', self.change, item, '卸载')
        def start(_):
            axis_local.playing = local_id
            return {'text': axis.dump(V2)}
        with patch.object(axis_local, 'playing', ''), patch.object(self.client, 'data', start):
            self.assertRaisesRegex(records.RecordError, '本场', self.change, item)
        axis_local.edit(self.store, EDIT, name)
        self.assertRaisesRegex(records.RecordError, '变化', self.change, item, '更新', True)
        self.assertEqual(self.store.load(name), EDIT)
        self.change(self.check(), '卸载', True)
        self.assertEqual(self.store.load(name+' 副本').loop, EDIT.loop)

    def test_full_disk_or_locked_file_leaves_everything_as_before(self):
        name, _ = self.install()
        axis_local.edit(self.store, EDIT, name)
        self.store.use(name)
        self.offer()
        item = self.check()
        before = self.files()
        move = Path.replace
        for blocked in (self.path, self.store.folder/(name+'.axis'), self.store.folder/self.store.USING):
            def replace_file(source, target):
                if target == blocked:
                    raise PermissionError
                return move(source, target)
            with self.subTest(blocked=blocked), patch.object(Path, 'replace', replace_file):
                action = '卸载' if blocked.name == self.store.USING else '更新'
                self.assertRaises(PermissionError, self.change, item, action, True)
                self.assertEqual(self.files(), before)
        with patch.object(records, 'write', side_effect=OSError('磁盘已满')):
            self.assertRaises(OSError, self.change, item, '更新', True)
        self.assertEqual(self.files(), before)

    def test_interrupted_cleanup_after_commit_keeps_new_version(self):
        self.install()
        self.offer()
        with patch.object(axis_local, 'rmtree') as cleanup:
            self.change(self.check())
            cleanup.assert_called_once_with(self.path.parent/'axis-pending', ignore_errors=True)
        self.assertEqual(self.check().row.version, '2.0.0')
        self.assertEqual(self.store.load(V2.name), V2)
        self.assertFalse((self.path.parent/'axis-pending').exists())

    def test_recovery_never_overwrites_a_later_edit_or_restores_a_broken_backup(self):
        name, _ = self.install()
        path = self.store.folder / (name+'.axis')
        pending = self.path.parent/'axis-pending'
        before = path.read_bytes()
        move = Path.replace
        def interrupt(source, target):
            if target == self.path:
                raise InterruptedError
            return move(source, target)
        with patch.object(axis_local, 'recover'), patch.object(Path, 'replace', interrupt):
            self.assertRaises(InterruptedError, axis_local.commit, self.store, [], [(path.name, before, b'new')])
        path.write_bytes(b'edited')
        self.assertRaises(records.RecordError, axis_local.recover, self.store)
        self.assertEqual(path.read_bytes(), b'edited')
        path.write_bytes(b'new')
        (pending/'old0').write_bytes(b'broken')
        self.assertRaises(records.RecordError, axis_local.recover, self.store)
        self.assertEqual(path.read_bytes(), b'new')

    def test_restart_after_each_write_restores_old_or_finishes_new(self):
        # 同一批操作覆盖新增副本、替换、清空选择和删除。模拟中断时不跑 finally 里的恢复。
        for stop in range(1, 20):
            with self.subTest(step=stop), TemporaryDirectory() as folder:
                root = Path(folder)
                store = axis.Store(root / 'axes')
                store.save(AXIS)
                store.use(AXIS.name)
                store.save(replace(EDIT, name='旧轴'))
                path = root / 'workshop' / 'installed.json'
                records.save(path, [])
                marked = wa.prepared(store, AXIS, AXIS.name, '1'*32)
                record = records.Record.create(self.client.origin, self.item, '1'*32, marked)
                changes = [('副本.axis', None, axis.dump(EDIT).encode()), (store.USING, AXIS.name.encode(), b''),
                           ('旧轴.axis', (store.folder/'旧轴.axis').read_bytes(), None),
                           (AXIS.name+'.axis', (store.folder/(AXIS.name+'.axis')).read_bytes(), marked)]
                steps = []

                def interrupt(fn):
                    def run(*args, **kwargs):
                        value = fn(*args, **kwargs)
                        if fn.__name__ != 'unlink' or args[0].parent == store.folder:
                            steps.append(fn.__name__)
                            if len(steps) == stop:
                                raise InterruptedError
                        return value
                    return run

                with (patch.object(axis_local, 'recover'), patch.object(axis_local, 'publish', interrupt(axis_local.publish)),
                      patch.object(Path, 'replace', interrupt(Path.replace)),
                      patch.object(Path, 'write_bytes', interrupt(Path.write_bytes)),
                      patch.object(Path, 'unlink', interrupt(Path.unlink))):
                    try:
                        axis_local.commit(store, [record], changes)
                    except InterruptedError:
                        pass
                restarted = axis.Store(store.folder)
                selected = axis_local.selected(restarted)
                committed = bool(records.load(path))
                self.assertEqual(restarted.load(AXIS.name), AXIS)
                self.assertEqual(wa.locate(restarted, record.local_id), AXIS.name if committed else '')
                self.assertEqual(selected, '' if committed else AXIS.name)
                for name, old, new in changes:
                    self.assertEqual(axis_local.contents(store.folder/name), new if committed else old)
                self.assertFalse((path.parent/'axis-pending').exists())
                if stop > len(steps):
                    self.assertTrue(committed)
                    self.assertGreater(len(steps), 10)
                    break
        else:
            self.fail('没有走完所有写入步骤')
