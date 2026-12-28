"""待核验记录刚写好就被别的程序占住（v0.0.37 红藤「桌边服务」反馈，1 人，三次都停在 WinError 32）。

杀毒、同步软件会打开刚写好的文件，Windows 这时不许换名和删除。测试自己开着同一个文件来重现：Python 的 open()
在 Windows 上同样不许别人换名、删除，报的就是那个错误；其他系统没有这种限制，用同类型的错误代替。
"""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src.daily_flow import failure, journal as records
from src.daily_flow.contracts import ActionPlan
from tests import test_vine_shop_newgame as games


def held(name, times=99, file=lambda path, args: path):
    """Path.<name> 的前 times 次调用，别的程序正开着 file 指的那个文件。返回补丁和每次调用的文件名。"""
    real, calls = getattr(Path, name), []

    def step(path, *args, **kwargs):
        calls.append(path.name)
        if len(calls) > times:
            return real(path, *args, **kwargs)
        with open(file(path, args), 'rb'):
            if os.name != 'nt':
                raise PermissionError(13, '占用')
            return real(path, *args, **kwargs)
    return patch.object(Path, name, step), calls


def no_waiting():
    return patch.object(records, 'BUSY_WAITS', (0,)*6, create=True)


class RecordTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.enterContext(no_waiting())
        self.start()

    def start(self):
        self.journal = records.ActionJournal(self.root/'daily-pending.json', self.root/'estate-pending.txt').vine_shop()
        self.token = self.journal.begin(ActionPlan('vine', 'shop_upgrade', 'shop', 'vine_upgrade',
                                                   '同族，秘密线索 8 → 5', mutating=True))
        self.before = self.journal.path.read_bytes()

    def confirm(self):
        return self.journal.confirm(self.token, '秘密线索 8 → 5')

    def mark(self):
        return self.journal.mark_uncertain(self.token, '红藤升级待核验：RuntimeError')

    def withdraw(self):
        return self.journal.withdraw_unsent(self.token)

    def files(self):
        return sorted(path.name for path in self.root.iterdir())

    def test_short_hold_only_delays_the_note(self):
        for file in (lambda path, args: path, lambda path, args: args[0]):      # 刚写好的临时文件；原来的记录
            busy, calls = held('replace', 3, file)
            with self.subTest(calls=calls), busy:
                self.mark()
                self.assertEqual(calls, ['daily-pending-vine-shop.json.tmp']*4)
                self.assertEqual(json.loads(self.journal.path.read_text('utf8'))['uncertain'], '红藤升级待核验：RuntimeError')
                self.assertEqual(self.files(), ['daily-pending-vine-shop.json'])
        self.confirm()                                                          # 之后仍认得出是同一笔
        self.assertEqual(self.files(), [])

    def test_short_hold_only_delays_the_removal(self):
        for step, result in ((self.confirm, None), (self.withdraw, True)):
            busy, calls = held('unlink', 3)
            with self.subTest(step.__name__), busy:
                self.assertEqual(step(), result)
                self.assertEqual(calls, ['daily-pending-vine-shop.json']*4)
                self.assertFalse(self.journal.has_pending())
            self.start()

    def test_lasting_hold_stops_with_advice_and_keeps_the_record(self):
        for name, step in (('replace', self.mark), ('unlink', self.confirm), ('unlink', self.withdraw)):
            busy, calls = held(name)
            with self.subTest(step.__name__), busy, self.assertRaises(PermissionError) as caught:
                step()
            said = str(caught.exception)
            self.assertIn('排除 ok-sp 的 configs 文件夹', said)
            self.assertEqual(len(calls), 7)
            self.assertEqual(self.journal.path.read_bytes(), self.before)       # 一个字节都没变
            self.assertTrue(self.journal.has_pending())
            self.assertEqual(records.classify_block(said).kind, records.KEPT)   # 提示去核对，不引导归档
            cause = failure.known_cause(said)
            self.assertEqual((cause.kind, cause.reason), (failure.Kind.STOPPED, said))
        self.confirm()                                                          # 占用结束后，同一笔照常核验
        self.assertFalse(self.journal.has_pending())

    def test_refused_reading_waits_too(self):
        real = Path.read_text
        for times in (3, 99):
            calls = []

            def read_text(path, *args, **kwargs):
                calls.append(path.name)
                if len(calls) <= times:
                    raise PermissionError(13, '占用')
                return real(path, *args, **kwargs)
            with self.subTest(times=times), patch.object(Path, 'read_text', read_text):
                if times == 3:
                    self.mark()
                    continue
                with self.assertRaisesRegex(records.PendingOperationError, '排除 ok-sp 的 configs 文件夹'):
                    self.confirm()
                self.assertEqual(len(calls), 7)
        self.assertTrue(self.journal.path.exists())

    def test_record_swapped_during_the_wait_is_never_removed(self):
        other = json.dumps({**json.loads(self.before), 'token': 'vine:shop_upgrade:2'}).encode('utf8')

        def unlink(path, **kwargs):
            path.write_bytes(other)
            raise PermissionError(13, '占用')
        with patch.object(Path, 'unlink', unlink):
            with self.assertRaisesRegex(records.PendingOperationError, '不匹配'):
                self.confirm()
            self.assertEqual(self.journal.path.read_bytes(), other)
            self.assertFalse(self.withdraw())
        self.assertEqual(self.journal.path.read_bytes(), other)


    def test_record_swapped_during_the_wait_is_never_overwritten(self):
        other = json.dumps({**json.loads(self.before), 'token': 'vine:shop_upgrade:2'}).encode('utf8')
        reserve = lambda: self.journal.reserve_overlay_close(self.token, 'vine')
        for step in (self.mark, reserve):
            for change in (lambda path: path.write_bytes(other),        # 换成了另一笔
                           lambda path: path.write_bytes(b'{'),         # 写坏了
                           lambda path: path.unlink()):                 # 没了
                self.journal.path.unlink(missing_ok=True)
                self.start()
                tried = []

                def replace(tmp, path):
                    tried.append(tmp.name)
                    change(Path(path))
                    raise PermissionError(13, '占用')
                with patch.object(self.journal, 'check_overlay_close'), patch.object(Path, 'replace', replace), \
                     self.subTest(step=step, change=change):
                    with self.assertRaisesRegex(records.PendingOperationError, '不匹配'):
                        step()
                    self.assertEqual(len(tried), 1)                     # 核对不上就不再换名
                    left = self.journal.path.read_bytes() if self.journal.path.exists() else None
                    self.assertIn(left, (other, b'{', None))
                    self.assertNotIn('daily-pending-vine-shop.json.tmp', self.files())


class WholeGameTests(games.NewGameCase):
    """第一次进店的那笔没看到回执，要写「结果不明」时文件正被占用。"""

    def test_short_hold_does_not_end_the_task(self):
        busy, calls = held('replace', 3)
        with no_waiting(), busy:
            game = self.play(['stage', *games.GAME, *games.GAME], shops=['unknown', 'ok'])
        self.assertEqual(len(calls), 4)
        self.assertEqual(game.sales, ['unknown'])       # 牌局继续，没有再买
        self.assertIn('本笔购买结果未确认，跳过购物，不影响其他任务', game.shop_notes())
        self.assertIn('红藤升级待核验', self.path.read_text('utf8'))

    def test_lasting_hold_stops_after_one_click(self):
        game = games.Game(self.open(), ['stage', *games.GAME, *games.GAME], shops=['unknown', 'ok'])
        with no_waiting():
            with held('replace')[0], self.assertRaisesRegex(PermissionError, '核对这一笔后再启动'):
                game.run()
            self.assertEqual(game.sales, ['unknown'])
            self.assert_kept(self.play(['resume', *games.GAME], shops=['ok']), self.path.read_bytes())   # 重新启动也不会再买


if __name__ == '__main__':
    unittest.main()
