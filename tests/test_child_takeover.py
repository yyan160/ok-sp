import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


@unittest.skipUnless(os.name == 'nt' and importlib.util.find_spec('ok'), '需要 Windows 和 ok-script')
class LiveTakeover(unittest.TestCase):
    def setUp(self):
        from src import child_takeover as t
        self.t=t
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(t,'ROOT',self.root))
        self.enterContext(patch.object(t.guard,'idle',return_value=True))

    def test_unsupported_or_protected_rejected(self):
        t=self.t
        for row in [['Run','ctfmon','ctfmon.exe'],['登录任务','task','powershell.exe'],
                    ['自定义','foo','demo.exe']]:
            t.guard.save(self.root/'selection.json',dict(version=1,rows=[row]))
            with self.assertRaises(ValueError):
                t.selected()
        with self.assertRaises(ValueError):
            t.link(('启动文件夹','../redirect.lnk','demo.exe'))

    def test_no_selection_no_worker(self):
        with patch.object(self.t,'launch') as start:
            self.assertIsNone(self.t.begin([]))
            start.assert_not_called()

    def test_normal_worker_requires_approved_current_selection(self):
        from types import SimpleNamespace
        from ok.child_session import protocol
        t = self.t
        rows = [('Run', 'Demo', 'Demo.exe')]
        t.guard.save(self.root / 'selection.json', dict(version=1, rows=[list(rows[0])]))
        tab = SimpleNamespace(settings={})
        with patch.object(t, 'launch') as launch:
            with self.assertRaises(ValueError):
                t.begin(rows, tab)
            launch.assert_not_called()
            tab.settings['startup_isolation'] = True
            launch.return_value.poll.return_value = None
            with patch.object(t, 'wait_for_ready'), patch.object(t, 'read_backup'), patch.object(t, 'verify'):
                token = t.begin(rows, tab)
        request = self.root / (token + '.request')
        self.assertEqual(protocol.read_json(request), {'approved': [list(rows[0])]})
        with (patch('win32api.OpenProcess'), patch.object(t, 'prepare') as prepare,
              patch.object(t, 'selected', return_value=[('Run', 'Other', 'Other.exe')])):
            with self.assertRaisesRegex(ValueError, 'selection changed'):
                t.supervise(123, token)
            prepare.assert_not_called()

    def test_restore_waits_and_keeps_conflicts(self):
        t=self.t
        rows=[dict(row=[kind,'demo','app.exe'],started=True) for kind in ('Run','登录任务')]
        t.backup(rows)
        self.assertNotIn('app.exe',t.journal_path().read_text())
        with patch.object(t,'transition',side_effect=[OSError(),None]) as mutate:
            t.guard.idle.return_value=False
            self.assertFalse(t.restore())
            mutate.assert_not_called()
            t.guard.idle.return_value=True
            self.assertFalse(t.restore())
            self.assertTrue(t.read_backup()[0]['done'])
            dest=t.archive_conflicts()
            self.assertTrue((dest/'pending.json').is_file())

    def prepare_split_link(self):
        t = self.t
        folder = self.root / 'Startup'
        folder.mkdir()
        self.local = self.root / 'LocalAppData'
        self.local.mkdir()
        item = folder / 'Example.lnk'
        item.write_bytes(bytes.fromhex('4c0000000114020000000000c000000000000046') + b'test')
        row = ['启动文件夹', item.name, 'Demo.exe']
        self.enterContext(patch.object(t, 'link', return_value=item))
        self.enterContext(patch.object(t, '_local_folder', return_value=self.local))
        fingerprint = t.guard.fingerprint(item)
        other = SimpleNamespace(stat=lambda: SimpleNamespace(st_dev=fingerprint['volume'] + 1))
        with patch.object(t, 'ROOT', other), patch.object(t, 'check_link', return_value=fingerprint):
            entries = t.prepare([row])
        return item, entries

    def test_split_volume_preserves_identity_and_recovers_from_journal(self):
        t = self.t
        item, entries = self.prepare_split_link()
        before = t.guard.fingerprint(item)
        t.apply(entries)
        entry = t.read_backup()[0]
        self.assertIn('local_hold', entry)
        parked = t.held(0, entry)
        self.assertEqual(parked.parent, self.local)
        self.assertNotEqual(parked.parent, t.ROOT)
        self.assertEqual(t.guard.fingerprint(parked), before)
        self.assertFalse(item.exists())
        self.assertTrue(t.restore())
        self.assertFalse(parked.exists())
        self.assertEqual(t.guard.fingerprint(item), before)
        self.assertFalse(t.journal_path().exists())

    def test_split_volume_user_change_keeps_both_files_and_archives_location(self):
        from ok.child_session import protocol
        t = self.t
        item, entries = self.prepare_split_link()
        original = item.read_bytes()
        before = t.guard.fingerprint(item)
        t.apply(entries)
        entry = t.read_backup()[0]
        parked = t.held(0, entry)
        self.assertEqual(t.guard.fingerprint(parked), before)
        item.write_bytes(b'user change')
        self.assertFalse(t.restore())
        dest = t.archive_conflicts()
        info = protocol.read_json(dest / 'held-0.json')
        self.assertEqual(item.read_bytes(), b'user change')
        self.assertTrue(parked.exists())
        self.assertEqual(t.guard.fingerprint(parked), before)
        self.assertFalse((dest / parked.name).exists())
        self.assertEqual(Path(info['backup']).read_bytes(), original)
        self.assertEqual(info['original'], str(item))

    def test_split_volume_rejects_startup_as_parking_directory(self):
        t = self.t
        folder = self.root / 'Startup'
        folder.mkdir()
        item = folder / 'Example.lnk'
        item.write_bytes(bytes.fromhex('4c0000000114020000000000c000000000000046') + b'test')
        row = ['启动文件夹', item.name, 'Demo.exe']
        real = t.guard.fingerprint(item)
        fingerprint = dict(real, volume=real['volume'] + 1)
        other = SimpleNamespace(stat=lambda: SimpleNamespace(st_dev=fingerprint['volume'] - 1))
        with patch.object(t, 'link', return_value=item), patch.object(t, 'check_link', return_value=fingerprint), \
                patch.object(t, '_local_folder', return_value=item.parent), patch.object(t, 'ROOT', other):
            with self.assertRaises(t.ShortcutVolumeError):
                t.prepare([row])
        self.assertTrue(item.exists())
        # 旧日志没有固定路径时也不能重新解析 LocalAppData。
        local = self.root / 'LocalAppData'
        local.mkdir()
        parked = local / ('ok-sp-' + 'a' * 32 + '.lnk.bak')
        entries = [dict(row=row, path=str(item), fingerprint=real, local_hold='a' * 32,
                        hold_path=str(parked), hold_volume=real['volume'])]
        with patch.object(t, '_local_folder', side_effect=AssertionError('must not resolve again')):
            self.assertEqual(t.held(0, entries[0]), parked)
        no_path = dict(entries[0])
        no_path.pop('hold_path', None)
        with self.assertRaises(t.ShortcutVolumeError):
            t.held(0, no_path)
        self.assertTrue(item.exists())

    def test_split_volume_rejects_wrong_volume_or_unreadable_parking_folder(self):
        t = self.t
        item, entries = self.prepare_split_link()
        parked = t.held(0, entries[0])
        # 暂存位置在 prepare() 解析一次并固定在加密日志中，后续不再读取 LocalAppData。
        self.assertEqual(entries[0]['hold_path'], str(parked))
        self.assertEqual(entries[0]['hold_volume'], parked.parent.stat().st_dev)
        with patch.object(t, '_local_folder', side_effect=AssertionError('must not resolve again')):
            self.assertEqual(t.held(0, entries[0]), parked)
        wrong_volume = dict(entries[0], hold_volume=entries[0]['hold_volume'] + 1)
        with self.assertRaises(t.ShortcutVolumeError):
            t.held(0, wrong_volume)
        with self.assertRaises(t.ShortcutVolumeError):
            t.held(0, dict(entries[0], hold_path='relative/ok-sp-x.lnk.bak'))
        # 记录中的暂存目录被移走或卷不匹配时拒绝使用。
        moved = dict(entries[0], hold_path=str(self.root / 'moved' / parked.name))
        with self.assertRaises(t.ShortcutVolumeError):
            t.held(0, moved)
        not_a_folder = self.root / 'not-a-directory'
        not_a_folder.write_text('x')
        with self.assertRaises(t.ShortcutVolumeError):
            t.held(0, dict(entries[0], hold_path=str(not_a_folder / parked.name)))
        bad_volume_dir = self.root / 'wrong-volume'
        bad_volume_dir.mkdir()
        with patch.object(Path, 'stat', return_value=SimpleNamespace(st_dev=8472, st_mode=0o40777)):
            with self.assertRaises(t.ShortcutVolumeError):
                t.held(0, dict(entries[0], hold_path=str(bad_volume_dir / parked.name)))
        self.assertTrue(item.exists())
        self.assertFalse(parked.exists())

    def test_split_volume_redirected_local_folder_between_takeover_and_restore(self):
        t = self.t
        item, entries = self.prepare_split_link()
        before = t.guard.fingerprint(item)
        original = item.read_bytes()
        t.apply(entries)
        entry = t.read_backup()[0]
        parked = Path(entry['hold_path'])
        self.assertEqual(parked.parent, self.local)
        self.assertEqual(t.guard.fingerprint(parked), before)
        # takeover 后把 LocalAppData 指向另一个目录 B（仍位于启动卷），旧暂存文件仍在 A。
        redirected = self.root / 'redirected-local'
        redirected.mkdir()
        with patch.object(t, '_local_folder', return_value=redirected):
            self.assertTrue(t.restore())
        self.assertFalse(t.journal_path().exists())
        self.assertFalse(parked.exists())
        self.assertEqual(t.guard.fingerprint(item), before)
        self.assertEqual(item.read_bytes(), original)

    def test_redirected_local_folder_conflict_archive_records_actual_stored_path_and_retains_original(self):
        from ok.child_session import protocol
        t = self.t
        item, entries = self.prepare_split_link()
        original = item.read_bytes()
        before = t.guard.fingerprint(item)
        t.apply(entries)
        entry = t.read_backup()[0]
        parked = Path(entry['hold_path'])
        self.assertEqual(t.guard.fingerprint(parked), before)
        user_new = b'user replacement'
        item.write_bytes(user_new)
        redirected = self.root / 'redirected-local'
        redirected.mkdir()
        with patch.object(t, '_local_folder', return_value=redirected):
            self.assertFalse(t.restore())
            dest = t.archive_conflicts()
        info = protocol.read_json(dest / 'held-0.json')
        self.assertEqual(item.read_bytes(), user_new)
        self.assertTrue(parked.exists())
        self.assertEqual(t.guard.fingerprint(parked), before)
        self.assertEqual(parked.read_bytes(), original)
        self.assertEqual(Path(info['backup']), parked)
        self.assertEqual(Path(info['original']), item)
        self.assertEqual(info['backup_volume'], parked.parent.stat().st_dev)
        self.assertEqual(info['backup_state'], 'verified')
        self.assertFalse((dest / parked.name).exists())
        self.assertFalse(t.journal_path().exists())
        self.assertTrue((dest / 'pending.json').is_file())

    def test_redirected_or_unavailable_staging_archive_still_records_path_without_moving_pending_early(self):
        from ok.child_session import protocol
        t = self.t
        item, entries = self.prepare_split_link()
        t.apply(entries)
        entry = t.read_backup()[0]
        parked = Path(entry['hold_path'])
        redirected = self.root / 'redirected-empty'
        redirected.mkdir()
        item.write_bytes(b'user change')
        with patch.object(t, '_local_folder', return_value=redirected):
            self.assertFalse(t.restore())
        parked.rename(parked.with_name('moved-away.bak'))
        dest = t.archive_conflicts()
        info = protocol.read_json(dest / 'held-0.json')
        self.assertEqual(Path(info['backup']), parked)
        self.assertEqual(Path(info['original']), item)
        self.assertEqual(info['backup_state'], 'unavailable')
        self.assertTrue((dest / 'pending.json').is_file())
        self.assertFalse(t.journal_path().exists())
        self.assertEqual(item.read_bytes(), b'user change')

    def test_split_volume_prepare_failure_reports_entry_and_page_names_it(self):
        from ok.child_session import protocol
        t = self.t
        folder = self.root / 'Startup'
        folder.mkdir(exist_ok=True)
        item = folder / 'Example.lnk'
        item.write_bytes(bytes.fromhex('4c0000000114020000000000c000000000000046') + b'test')
        row = ['启动文件夹', item.name, 'Demo.exe']
        real = t.guard.fingerprint(item)
        # 真实 ROOT 位于本机另一卷，临时启动快捷方式所在卷与它不同。
        fingerprint = dict(real, volume=real['volume'] + 1)
        token = 'c' * 32
        t.guard.save(t.ROOT / (token + '.request'), [row])
        bad_dir = self.root / 'not-a-directory-here'
        with patch.object(t, 'link', return_value=item), \
                patch.object(t, 'check_link', return_value=fingerprint), \
                patch.object(t, '_local_folder', return_value=bad_dir), \
                patch.object(t.isolation, 'TAKEOVER', True), patch.object(t, 'selected', return_value=[row]), \
                patch('win32api.OpenProcess') as open_process, \
                patch('win32event.WaitForSingleObject', side_effect=lambda owner, timeout: 0 if timeout == 0 else 258):
            open_process.return_value.Close = lambda: None
            with self.assertRaises(t.ShortcutVolumeError):
                t.supervise(123, token)
        self.assertEqual(protocol.read_json(t.ROOT / 'failed.json'),
                         {'reason': 'shortcut_volume', 'type': '启动文件夹', 'name': item.name})
        self.assertTrue(item.exists())
        self.assertFalse(t.journal_path().exists())
        process = SimpleNamespace(poll=lambda: 1)
        with self.assertRaisesRegex(RuntimeError, item.name) as caught:
            t.wait_for_ready(process, token, None)
        self.assertIn('本地应用数据目录', str(caught.exception))

    def test_split_volume_parking_permission_failure_preserves_source_and_names_entry(self):
        from ok.child_session import protocol
        t = self.t
        item, entries = self.prepare_split_link()
        before = item.read_bytes()
        parked = t.held(0, entries[0])
        real_rename = Path.rename
        def deny(source, destination):
            if Path(source) == item and Path(destination) == parked:
                raise PermissionError('parking directory denied')
            return real_rename(source, destination)
        with patch.object(Path, 'rename', deny):
            with self.assertRaises(PermissionError):
                t.apply(entries)
        self.assertEqual(item.read_bytes(), before)
        self.assertFalse(parked.exists())
        self.assertEqual(protocol.read_json(t.ROOT / 'failed.json'), {'name': item.name, 'type': '启动文件夹'})
        with self.assertRaisesRegex(RuntimeError, item.name) as caught:
            t.wait_for_ready(SimpleNamespace(poll=lambda: 1), 'd' * 32, None)
        self.assertIn('权限', str(caught.exception))
        self.assertTrue(t.journal_path().exists())
        self.assertTrue(t.restore())
        self.assertFalse(t.journal_path().exists())
        self.assertEqual(item.read_bytes(), before)

    def test_split_volume_user_edit_after_prepare_blocks_apply_without_overwrite(self):
        from ok.child_session import protocol
        t = self.t
        item, entries = self.prepare_split_link()
        parked = t.held(0, entries[0])
        edited = item.read_bytes() + b'user edit'
        item.write_bytes(edited)
        with self.assertRaisesRegex(ValueError, '快捷方式发生变化'):
            t.apply(entries)
        self.assertEqual(item.read_bytes(), edited)
        self.assertFalse(parked.exists())
        self.assertEqual(protocol.read_json(t.ROOT / 'failed.json'), {'name': item.name, 'type': '启动文件夹'})
        self.assertTrue(t.restore())
        self.assertFalse(t.journal_path().exists())
        self.assertEqual(item.read_bytes(), edited)

    def test_split_volume_worker_interrupted_after_rename_recovers_from_journal(self):
        t = self.t
        item, entries = self.prepare_split_link()
        before = t.guard.fingerprint(item)
        parked = t.held(0, entries[0])
        real_rename = Path.rename
        def killed(source, destination):
            result = real_rename(source, destination)
            if Path(source) == item and Path(destination) == parked:
                raise SystemExit('worker interrupted after rename')
            return result
        with patch.object(Path, 'rename', killed):
            with self.assertRaises(SystemExit):
                t.apply(entries)
        pending = t.read_backup()
        self.assertEqual(len(pending), 1)
        self.assertIn('local_hold', pending[0])
        self.assertTrue(pending[0]['intent'])
        self.assertNotIn('started', pending[0])
        self.assertFalse(item.exists())
        self.assertEqual(t.guard.fingerprint(parked), before)
        self.assertTrue(t.journal_path().exists())
        self.assertTrue(t.restore())
        self.assertFalse(parked.exists())
        self.assertFalse(t.journal_path().exists())
        self.assertEqual(t.guard.fingerprint(item), before)

    def test_split_volume_restore_interrupted_after_rename_is_idempotent(self):
        t = self.t
        item, entries = self.prepare_split_link()
        before = t.guard.fingerprint(item)
        parked = t.held(0, entries[0])
        t.apply(entries)
        real_rename = Path.rename
        def killed(source, destination):
            result = real_rename(source, destination)
            if Path(source) == parked and Path(destination) == item:
                raise SystemExit('worker interrupted during restore')
            return result
        with patch.object(Path, 'rename', killed):
            with self.assertRaises(SystemExit):
                t.restore()
        self.assertEqual(t.guard.fingerprint(item), before)
        self.assertFalse(parked.exists())
        self.assertTrue(t.journal_path().exists())
        self.assertTrue(t.restore())
        self.assertFalse(t.journal_path().exists())
        self.assertEqual(t.guard.fingerprint(item), before)

    def test_split_volume_restore_permission_failure_keeps_journal_for_retry(self):
        from ok.child_session import protocol
        t = self.t
        item, entries = self.prepare_split_link()
        before = t.guard.fingerprint(item)
        parked = t.held(0, entries[0])
        t.apply(entries)
        real_rename = Path.rename
        def deny(source, destination):
            if Path(source) == parked and Path(destination) == item:
                raise PermissionError('startup folder denied')
            return real_rename(source, destination)
        with patch.object(Path, 'rename', deny):
            self.assertFalse(t.restore())
        self.assertEqual(protocol.read_json(t.ROOT / 'result.json'), {'conflicts': [item.name]})
        self.assertTrue(t.journal_path().exists())
        self.assertTrue(parked.exists())
        self.assertFalse(item.exists())
        self.assertTrue(t.restore())
        self.assertFalse(t.journal_path().exists())
        self.assertFalse(parked.exists())
        self.assertEqual(t.guard.fingerprint(item), before)

    def test_split_volume_conflict_archive_retry_reuses_directory_and_keeps_local_backup(self):
        from ok.child_session import protocol
        t = self.t
        item, entries = self.prepare_split_link()
        t.apply(entries)
        entry = t.read_backup()[0]
        parked = t.held(0, entry)
        before = t.guard.fingerprint(parked)
        original = parked.read_bytes()
        user_new = b'user replacement'
        item.write_bytes(user_new)
        self.assertFalse(t.restore())
        self.assertTrue(parked.exists())
        real_rename = Path.rename
        attempts = []
        def locked(source, destination):
            if Path(source) == t.journal_path():
                attempts.append(1)
                if len(attempts) == 1:
                    raise PermissionError('journal locked')
            return real_rename(source, destination)
        with patch.object(Path, 'rename', locked):
            with self.assertRaises(PermissionError):
                t.archive_conflicts()
        dirs = list(t.ROOT.glob('conflict-*'))
        self.assertEqual(len(dirs), 1)
        dest = dirs[0]
        pointer = dest / 'held-0.json'
        self.assertTrue(pointer.is_file())
        self.assertTrue(t.journal_path().exists())
        self.assertEqual(t.guard.fingerprint(parked), before)
        self.assertEqual(item.read_bytes(), user_new)
        self.assertEqual(t.archive_conflicts(), dest)
        self.assertEqual(list(t.ROOT.glob('conflict-*')), [dest])
        self.assertFalse(t.journal_path().exists())
        self.assertTrue((dest / 'pending.json').is_file())
        self.assertEqual(protocol.read_json(dest / 'pending.json')['version'], 2)
        self.assertEqual(protocol.read_json(pointer), {'backup': str(parked), 'original': str(item),
                                                       'backup_volume': parked.parent.stat().st_dev,
                                                       'backup_state': 'verified'})
        self.assertTrue(parked.exists())
        self.assertEqual(t.guard.fingerprint(parked), before)
        self.assertEqual(parked.read_bytes(), original)
        self.assertEqual(item.read_bytes(), user_new)

    def test_legacy_same_volume_shortcut_journal_without_local_hold_still_restores(self):
        from ok.child_session import protocol
        t = self.t
        for version in (1, 2):
            with self.subTest(version=version):
                folder = self.root / f'Startup{version}'
                folder.mkdir()
                item = folder / 'Legacy.lnk'
                item.write_bytes(bytes.fromhex('4c0000000114020000000000c000000000000046') + b'legacy')
                row = ['启动文件夹', item.name, 'Demo.exe']
                before = t.guard.fingerprint(item)
                entry = dict(row=row, path=str(item), fingerprint=before, started=True)
                parked = t.held(0, entry)
                self.assertEqual(parked, t.ROOT / 'held-0.lnk')
                item.rename(parked)
                t.backup([entry])
                old = protocol.read_json(t.journal_path())
                t.guard.save(t.journal_path(), dict(old, version=version))
                with patch.object(t, 'link', return_value=item):
                    self.assertTrue(t.restore())
                self.assertFalse(t.journal_path().exists())
                self.assertFalse(parked.exists())
                self.assertEqual(t.guard.fingerprint(item), before)

    def test_normal_authorized_shortcut_restored_after_disconnect(self):
        from ok.child_session import win_api
        from types import SimpleNamespace
        t = self.t
        item = self.root / 'sample.lnk'
        data = bytes.fromhex('4c0000000114020000000000c000000000000046') + b'test'
        item.write_bytes(data)
        row = ['启动文件夹', item.name, 'Demo.exe']
        t.guard.save(self.root / 'selection.json', dict(version=1, rows=[row]))
        tab = SimpleNamespace(settings={'startup_isolation': True})
        with patch.object(t, 'launch') as launch:
            launch.return_value.poll.return_value = None
            with patch.object(t, 'wait_for_ready'), patch.object(t, 'read_backup'), patch.object(t, 'verify'):
                token = t.begin(t.selected(), tab)

        def connected():
            self.assertFalse(item.exists())
            self.assertTrue(t.journal_path().exists())
            self.assertEqual(t.held(0).read_bytes(), data)
            t.connected(token)
            t.release(token)
            return 7

        with (patch.object(t, 'link', return_value=item),
              patch.object(t, 'check_link', return_value=t.guard.fingerprint(item)),
              patch('win32api.OpenProcess'), patch('win32event.WaitForSingleObject', return_value=258),
              patch.object(win_api, 'child_session_id', side_effect=connected), patch.object(t.time, 'sleep')):
            t.supervise(123, token)
        self.assertEqual(item.read_bytes(), data)
        self.assertFalse(t.held(0).exists())
        self.assertFalse(t.journal_path().exists())

    def test_portable_worker_imports_before_validating_request(self):
        import subprocess
        import sys
        # 无效令牌在打开锁文件或执行任何接管操作前即被拒绝。
        result = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', self.t.__file__, '0', 'invalid'],
                                cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                encoding='utf8', errors='replace', timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('badly formed hexadecimal UUID', result.stdout)

    def test_partial_rollback(self):
        t=self.t
        entries=[dict(row=['Run',str(i),'sample.exe']) for i in range(3)]
        def fail_after_write(entry, index, restore=False):
            entry['started'] = True
            if index == 1 and not restore:
                raise OSError()

        with patch.object(t, 'transition', side_effect=fail_after_write) as action:
            with self.assertRaises(OSError):
                t.apply(entries)
            self.assertTrue(t.restore())
            self.assertEqual([c.args[1] for c in action.call_args_list],[0,1,1,0])
            self.assertFalse(t.journal_path().exists())

    def test_user_removed_run_before_apply_is_not_recreated(self):
        t = self.t
        entry = dict(row=['Run', 'demo', 'sample.exe'], original=['sample.exe', 1])
        with (patch.object(t, 'key'), patch.object(t, 'run_value', return_value=None),
              patch('winreg.DeleteValue') as delete, patch('winreg.SetValueEx') as write):
            with self.assertRaisesRegex(ValueError, 'Run 已变化'):
                t.apply([entry])
            self.assertTrue(t.restore())
            delete.assert_not_called()
            write.assert_not_called()

    def test_user_disabled_logon_task_before_apply_stays_disabled(self):
        from types import SimpleNamespace

        t = self.t
        xml = '<Task><Settings><Enabled>true</Enabled></Settings></Task>'
        entry = dict(row=['登录任务', 'demo', 'sample.exe'], xml=xml)
        task = SimpleNamespace(Xml=xml.replace('true', 'false'), Enabled=False)
        with patch.object(t, 'task_for', return_value=task):
            with self.assertRaisesRegex(ValueError, '任务状态变化'):
                t.apply([entry])
            self.assertTrue(t.restore())
            self.assertFalse(task.Enabled)

    def test_mixed_batch_only_restores_our_changes(self):
        t = self.t
        values = {'first': ['sample.exe', 1]}
        entries = [dict(row=['Run', name, 'sample.exe'], original=['sample.exe', 1])
                   for name in ('first', 'removed')]

        def write(key, name, reserved, kind, value):
            values[name] = [value, kind]

        with (patch.object(t, 'key'), patch.object(t, 'run_value', side_effect=lambda key, name: values.get(name)),
              patch('winreg.DeleteValue', side_effect=lambda key, name: values.pop(name)),
              patch('winreg.SetValueEx', side_effect=write)):
            with self.assertRaisesRegex(ValueError, 'Run 已变化'):
                t.apply(entries)
            self.assertEqual(values, {})
            self.assertTrue(t.restore())
            self.assertEqual(values, {'first': ['sample.exe', 1]})

    def test_interrupted_intent_never_recreates_missing_run(self):
        t = self.t
        entry = dict(row=['Run', 'demo', 'sample.exe'], original=['sample.exe', 1])
        with patch.object(t, 'transition', side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                t.apply([entry])
        pending, = t.read_backup()
        self.assertTrue(pending['intent'])
        self.assertNotIn('started', pending)
        with (patch.object(t, 'key'), patch.object(t, 'run_value', return_value=None) as read,
              patch('winreg.SetValueEx') as write):
            self.assertFalse(t.restore())
            self.assertTrue(t.journal_path().exists())
            write.assert_not_called()
            read.return_value = entry['original']
            self.assertTrue(t.restore())
            write.assert_not_called()

    def test_legacy_started_is_not_proof_of_run_deletion(self):
        from ok.child_session import protocol
        t = self.t
        entry = dict(row=['Run', 'demo', 'sample.exe'], original=['sample.exe', 1], started=True)
        t.backup([entry])
        old = protocol.read_json(t.journal_path())
        t.guard.save(t.journal_path(), dict(old, version=1))
        with (patch.object(t, 'key'), patch.object(t, 'run_value', return_value=None),
              patch('winreg.SetValueEx') as write):
            self.assertFalse(t.restore())
            write.assert_not_called()

    def test_interrupted_msix_write_without_snapshot_stays_pending(self):
        t = self.t
        entry = dict(row=['MSIX', 'App / Id', 'app.exe'], original={'values': {'State': [2, 4]}, 'stamp': 10})
        disabled = {'values': {'State': [0, 4]}, 'stamp': 11}
        with (patch.object(t, 'key'), patch.object(t.guard, 'read', side_effect=[entry['original'], SystemExit()]),
              patch('winreg.SetValueEx') as write):
            with self.assertRaises(SystemExit):
                t.apply([entry])
            write.assert_called_once()
        with (patch.object(t, 'key'), patch.object(t.guard, 'read', return_value=disabled) as read,
              patch('winreg.SetValueEx') as write):
            self.assertFalse(t.restore())
            self.assertNotIn('applied', t.read_backup()[0])
            read.return_value = dict(disabled, stamp=12)
            self.assertFalse(t.restore())
            write.assert_not_called()
            read.return_value = entry['original']
            self.assertTrue(t.restore())
            write.assert_not_called()

    def test_interrupted_task_write_does_not_enable_user_disabled_task(self):
        from types import SimpleNamespace
        t = self.t
        xml = '<Task><Settings><Enabled>true</Enabled></Settings></Task>'
        t.backup([dict(row=['登录任务', 'demo', 'sample.exe'], xml=xml, intent=True)])
        task = SimpleNamespace(Xml=xml, Enabled=False)
        with patch.object(t, 'task_for', return_value=task):
            self.assertFalse(t.restore())
            self.assertFalse(task.Enabled)

    def test_worker_waits_for_cancel_and_final_session_teardown(self):
        from ok.child_session import win_api
        t = self.t
        token = 'a' * 32
        t.guard.save(t.ROOT/(token + '.request'), [])
        events = []
        def observe():
            events.append('poll')
            if len(events) == 1:
                # WTS 已经短暂报告过子会话，RDP 仍未完成。
                return 7
            if len(events) == 3:
                t.release(token)
            return None
        def ready(_):
            (t.ROOT/'game-size.json').touch()
        with (patch.object(t.isolation, 'TAKEOVER', True), patch.object(t, 'selected', return_value=[]),
              patch.object(t, 'verify', side_effect=ready), patch('win32api.OpenProcess'),
              patch('win32event.WaitForSingleObject', side_effect=[258] * 4),
              patch.object(win_api, 'child_session_id', side_effect=observe),
              patch.object(t.time, 'sleep'), patch.object(t, 'restore_all', side_effect=lambda: events.append('restore'))):
            t.guard.idle.side_effect = [True, False, True, True]
            t.supervise(123, token)
        self.assertEqual(events, ['poll', 'poll', 'poll', 'restore'])
        self.assertEqual(t.guard.idle.call_count, 4)

    def test_confirmed_login_can_recover_on_logoff_without_callback(self):
        from ok.child_session import win_api
        t = self.t
        token = 'b' * 32
        t.guard.save(t.ROOT/(token + '.request'), [])
        def ready(_):
            t.journal_path().touch()
            t.connected(token)
        with (patch.object(t.isolation, 'TAKEOVER', True), patch.object(t, 'selected', return_value=[]),
              patch.object(t, 'verify', side_effect=ready), patch('win32api.OpenProcess'),
              patch('win32event.WaitForSingleObject', side_effect=[258] * 3),
              patch.object(win_api, 'child_session_id', side_effect=[7, None]),
              patch.object(t.time, 'sleep'), patch.object(t, 'restore_all') as restore):
            t.guard.idle.side_effect = [False, True, True, True]
            t.supervise(123, token)
            restore.assert_called_once()
        self.assertFalse((t.ROOT/(token + '.connected')).exists())

    def test_archive_retry_reuses_first_directory(self):
        t = self.t
        rows = [dict(row=['启动文件夹', name, 'app.exe'], started=True) for name in ('a.lnk', 'b.lnk')]
        t.backup(rows)
        t.guard.save(t.ROOT/'result.json', dict(conflicts=['a.lnk', 'b.lnk']))
        for i in range(2):
            t.held(i).write_text(str(i))
        rename = Path.rename
        def interrupt(path, dest):
            if path == t.held(1):
                raise PermissionError()
            return rename(path, dest)
        with patch.object(Path, 'rename', interrupt), self.assertRaises(PermissionError):
            t.archive_conflicts()
        dest = t.archive_conflicts()
        self.assertEqual(list(t.ROOT.glob('conflict-*')), [dest])
        self.assertTrue((dest/'pending.json').is_file())
        for i in range(2):
            self.assertEqual((dest/t.held(i).name).read_text(), str(i))

    def test_msix_user_change_same_value(self):
        t=self.t
        original={'values':{'State':[2,4]},'stamp':10}
        applied={'values':{'State':[0,4]},'stamp':11}
        item=dict(row=['MSIX','App / Id','app.exe'],original=original,applied=applied)
        with patch.object(t,'key'),patch.object(t.guard,'read',return_value=dict(applied,stamp=12)),patch('winreg.SetValueEx') as write:
            with self.assertRaises(ValueError):
                t.transition(item,0,True)
            write.assert_not_called()
        enabled = {'values': {'State': [2, 4], 'UserEnabledStartupOnce': [1, 4]}, 'stamp': 13}
        with patch.object(t,'key'),patch.object(t.guard,'read',return_value=enabled),patch('winreg.SetValueEx') as write:
            t.transition(item,0,True)
            write.assert_not_called()
