"""抽卡总结页离屏测试：记录是编的，导入换成假的，不启动游戏。"""
import importlib.util
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from src.gacha import PROBLEMS
from src.gacha.importer import Result
from src.gacha.records import Store
from src.gacha.stats import POOLS


def pulls(pool, golds, rest=0):
    """golds：[(名字, 第几抽出, 是否 UP)]"""
    rows = [row for name, count, up in golds for row in [('短剑', 3, False)]*(count-1)+[(name, 5, up)]]
    return [{'pool': pool, 'name': name, 'time': f'2026-12-{i//1440+1:02} {i//60%24:02}:{i%60:02}:00', 'star': star,
             'up': up} for i, (name, star, up) in enumerate(rows+[('短剑', 3, False)]*rest)]


ROLES = pulls('2001', [('红蔷薇', 34, True), ('海基', 62, False), ('灰姑娘', 38, True)], 41)
WEAPONS = pulls('3001', [('石中流火之谜', 46, True)], 3)


@unittest.skipUnless(importlib.util.find_spec('PySide6'), '离屏界面测试需要 PySide6')
class GachaPageTests(unittest.TestCase):
    NEW = False  # 原版界面；下面的 NewLookTests 在新界面上把同一套要求再过一遍

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name)/'gacha')

    def page(self, importer=None, width=1200):
        from src.gacha import page
        shown = page.GachaPage(self.store, importer)
        self.addCleanup(shown.deleteLater)
        shown.resize(width, 800)
        shown.show()
        self.settle()
        return shown

    def settle(self, done=lambda: False, seconds=.45):
        until = time.monotonic()+seconds
        while time.monotonic() < until and not done():
            self.app.processEvents()
            time.sleep(.005)

    def cards(self, page):
        return [stats.pool.name for _, stats, _ in page.records._arrange(page.records.width())[1]]

    def click(self, widget, point):
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        at, left = QPointF(point), Qt.MouseButton.LeftButton
        self.app.sendEvent(widget, QMouseEvent(QEvent.Type.MouseButtonPress, at, widget.mapToGlobal(at), left, left,
                                               Qt.KeyboardModifier.NoModifier))

    def words(self, widget):
        from PySide6.QtWidgets import QLabel
        return [label.text() for label in widget.findChildren(QLabel)]

    def drawn_words(self, widget):
        """自画的部分没有标签可读，记下它画了哪些字。"""
        from src.gacha import board
        seen, write = [], board.write

        def writing(painter, rect, text, *args, **kwargs):
            seen.append(text)
            return write(painter, rect, text, *args, **kwargs)
        with patch.object(board, 'write', writing):
            widget.grab()
        return seen

    def poster_words(self, summary):
        from src.gacha.poster import Poster
        with patch.object(Poster, '_say', autospec=True, side_effect=Poster._say) as said:
            Poster(summary).draw()
        return [call.args[1] for call in said.call_args_list]

    def turn(self, tabs, key):
        """换到分段里的另一格。新界面的是自画的，就真的点那一格。"""
        if not self.NEW:
            return tabs.set_current(key)
        from PySide6.QtCore import QPointF
        index = ('pool', 'list').count(key) ^ 1
        self.click(tabs, QPointF((tabs.edges[index]+tabs.edges[index+1])/2, tabs.height()/2))
        self.assertEqual(tabs.current, index)

    def remove(self, page):
        page._remove() if self.NEW else page.remove.click()  # 新界面收在「更多」里

    def switch(self, page, uid):
        if self.NEW:
            page.account._choose(page.account.options.index(uid))
        else:
            page.account.setCurrentText(uid)

    def test_first_import_from_the_empty_page(self):
        go = threading.Event()

        def importer(store, progress, stop):
            progress(POOLS[0], 1, 5)
            progress(POOLS[0], 4, 20)
            go.wait(5)
            return Result('100200300', {'2001': len(ROLES)}, {'2001': store.add('100200300', ROLES)})

        page = self.page(importer)
        self.assertTrue(page.empty.isVisible())
        self.assertFalse(page.hero.isVisible() or page.body.isVisible() or page.button.isVisible())
        with patch('src.gacha.page.threading.Thread'):
            page._press()
        self.assertEqual(page.empty_text.text(), '正在打开游戏里的破幕记录')
        page._stop = None
        page.empty_button.click()
        self.settle(lambda: '20' in page.empty_text.text())
        self.assertEqual((page.empty_text.text(), page.empty_button.text()), ('正在读取限定角色 · 第 4 页 · 20 条', '取消'))
        go.set()
        with patch('src.gacha.page.show_toast') as toast:
            self.settle(lambda: page._stop is None, 5)
        self.assertEqual(toast.call_args.args[1], f'导入完成，新增 {len(ROLES)} 条')
        self.assertFalse(page.empty.isVisible())
        self.assertEqual((page.uid, page.button.text(), page.button.isEnabled()), ('100200300', '一键导入', True))
        self.assertTrue(page.when.text().startswith('上次导入 今天'))
        self.assertEqual(self.cards(page), ['限定角色'])

    def test_failure_says_what_to_do_and_keeps_the_records(self):
        self.store.add('1', ROLES)
        answers = [Result(problem=PROBLEMS['start']),
                   Result('1', {'2001': 5}, {'2001': 5}, ('有卡池没有读出来', '「限定武器」第 2 页没有翻过去。回到大世界，再点「一键导入」。'))]
        page = self.page(lambda *_: answers.pop(0))
        for what, todo in (('没有连上游戏', '打开游戏进到大世界，再点「一键导入」。'),
                           ('有卡池没有读出来', '「限定武器」第 2 页没有翻过去。回到大世界，再点「一键导入」。读完的 5 条已经存好。')):
            page.button.click()
            self.settle(lambda: page._stop is None, 5)
            self.assertTrue(page.notice.isVisible())
            self.assertEqual(page.what.text(), what)
            self.assertEqual(page.todo.text(), todo)
            self.assertEqual(page.summary.total, len(ROLES))

    def test_a_half_read_pool_is_marked_until_it_is_whole(self):
        """卡池列表、记录、总览和长图上都写着没读全；只看它时还写着停在第几页、为什么。读全以后这些字就没有了。"""
        gap = dict(page=23, why='的页码没有认清', least=31, most=35, cut=True)
        self.store.add('1', WEAPONS)
        self.store.keep('1', '2001', ROLES[60:], gap)
        page = self.page()
        self.settle()
        self.assertEqual((page.summary.total, page.summary.note), (len(ROLES)-60+len(WEAPONS), '限定角色没读全，先按读到的算'))
        self.assertIn('没读全，还差 31 到 35 条', self.drawn_words(page.pools))
        words = self.drawn_words(page.records)
        self.assertIn('115 抽 · 五星 2 个 · 平均 38 抽出金 · 没读全', words)
        self.assertEqual([word for word in words if word.endswith('+')], ['36+'])   # 缺口后面的第一个，只多不少
        self.assertLessEqual({'115 抽 · 2 个五星 · 平均 38 抽出金 · 没读全', '36+'}, set(self.poster_words(page.summary)))
        page.pools.pick('2001')
        self.settle()
        self.assertIn('没读全，还差 31 到 35 条 · 第 23 页的页码没有认清 · 暂存 115 条', self.drawn_words(page.records))
        rect, gold = page.records._arrange(page.records.width())[1][0][2][-1]
        self.click(page.records, rect.center())
        if self.NEW:
            sheet = page.records.sheets[id(gold)]
            self.settle(lambda: sheet.grow.x > .99, 2)
            self.assertIn('更早的没读到，抽数只多不少', self.drawn_words(sheet))
        else:
            self.assertIn('更早的没读到，抽数只多不少', self.words(page.records.detail))
        self.store.add('1', ROLES, '2001')
        page.pools.pick('')
        page.reload()
        self.settle()
        drawn = self.drawn_words(page.pools)+self.drawn_words(page.records)+self.poster_words(page.summary)
        self.assertEqual([word for word in drawn if '没读' in word or word.endswith('+')], [])

    def test_only_the_remaining_entries_are_marked_as_staged(self):
        gap = dict(page=3, why='没有翻过去', least=1, most=5, cut=True)
        self.store.keep('1', '2001', ROLES[:10], gap)
        self.store.keep('1', '2001', ROLES[20:30], gap)
        page = self.page()
        page.pools.pick('2001')
        self.settle()
        self.assertEqual(page.summary.note, '限定角色没读全，分开存的暂不算')
        self.assertIn('没读全，暂存 20 条 · 第 3 页没有翻过去 · 分 2 段保存，未计入统计', self.drawn_words(page.records))
        self.store.add('1', ROLES[5:], '2001')
        page.reload()
        self.settle()
        self.assertIn('没读全，暂存 5 条', self.drawn_words(page.pools))
        self.assertEqual(page.summary.total, len(ROLES)-5)

    def test_a_pool_without_gold_still_shows_its_gap_on_the_poster(self):
        gap = dict(page=2, why='没有翻过去', least=1, most=5, cut=True)
        self.store.keep('1', '1001', pulls('1001', [], 5), gap)
        page = self.page()
        self.assertIn('常驻角色没读全', page.summary.note)
        self.assertIn('5 抽 · 0 个五星 · 没读全', self.poster_words(page.summary))

    def test_first_page_problem_stays_visible_after_reopening(self):
        gap = dict(page=1, why='的页码没有认清', least=0, most=0, cut=True)
        self.store.keep('1', '1001', [], gap)
        page = self.page()
        page.pools.pick('1001')
        self.settle()
        self.assertIn('没读全，还差几条不确定 · 第 1 页的页码没有认清', self.drawn_words(page.records))

    def test_second_press_cancels(self):
        def importer(store, progress, stop):
            stop.wait(5)
            return Result(problem=PROBLEMS['stopped'])
        page = self.page(importer)
        wide = page.empty_button.width()
        page.empty_button.click()
        self.settle(seconds=.02)
        self.assertEqual((page.empty_button.text(), page.empty_button.width()), ('取消', wide))  # 换字不变宽窄
        page.empty_button.click()
        self.assertEqual((page.empty_button.text(), page.empty_button.isEnabled()), ('正在取消', False))
        with patch('src.gacha.page.show_toast') as toast:
            self.settle(lambda: page._stop is None, 5)
        self.assertEqual(toast.call_args.args[1], '已取消导入')
        self.assertEqual((page.empty_button.text(), page.empty_button.isEnabled()), ('一键导入', True))

    def test_an_error_nobody_expected_does_not_leave_the_button_stuck(self):
        page = self.page(lambda *_: 1/0)
        with patch('threading.excepthook'):
            page.empty_button.click()
            self.settle(lambda: page._stop is None, 5)
        self.assertEqual((page.empty_button.text(), page.what.text()), ('一键导入', '没有连上游戏'))

    def test_accounts_filter_and_delete(self):
        self.store.add('1', ROLES)
        time.sleep(.02)
        self.store.add('2', ROLES+WEAPONS)
        page = self.page()
        self.assertEqual((page.uid, self.cards(page)), ('2', ['限定角色', '限定武器']))
        self.turn(page.order, 'time')
        self.assertEqual(self.cards(page), ['最近出金'])
        times = [gold.time for _, gold in page.records._arrange(page.records.width())[1][0][2]]
        self.assertEqual((len(times), times), (4, sorted(times, reverse=True)))
        page.pools.pick('3001')
        self.assertEqual((self.cards(page), page.order.isVisible()), (['限定武器'], False))
        page.pools.pick('1002')
        self.assertEqual(self.cards(page), ['常驻武器'])  # 没有记录也有一张卡片说明
        page.pools.pick('')
        self.turn(page.order, 'pool')
        self.switch(page, '1')
        self.assertEqual((page.uid, self.cards(page)), ('1', ['限定角色']))
        with patch('src.gacha.page.confirm', return_value=False):
            self.remove(page)
        self.assertEqual(self.store.accounts(), ['2', '1'])
        with patch('src.gacha.page.confirm', return_value=True) as asked:
            self.remove(page)
        self.assertTrue(asked.call_args.kwargs['danger'])
        self.assertEqual((self.store.accounts(), page.uid), (['2'], '2'))
        with patch('src.gacha.page.confirm', return_value=True), patch('src.gacha.records.Path.unlink', side_effect=PermissionError):
            self.remove(page)  # 文件正被别的程序用着
        self.assertEqual((self.store.accounts(), page.uid, page.what.text()), (['2'], '2', '这份记录没能删掉'))

    def test_a_click_on_a_five_star_shows_its_details(self):
        self.store.add('1', ROLES)
        page = self.page()
        for look in ('list', 'cards'):
            self.turn(page.look, look)
            seen = {}
            for rect, gold in page.records._arrange(page.records.width())[1][0][2]:
                self.click(page.records, rect.center())
                if self.NEW:  # 这一行自己展开，再点一次收回
                    sheet = page.records.sheets[id(gold)]
                    self.settle(lambda: sheet.grow.x > .99, 2)
                    seen[gold.name] = self.drawn_words(sheet)
                    self.click(sheet, sheet.rect().center())
                    self.settle(lambda: not page.records.sheets, 2)
                    self.assertEqual(page.records.sheets, {})
                    continue
                self.assertTrue(page.records.detail.isVisible())
                seen[gold.name] = self.words(page.records.detail)
            if self.NEW:
                for word in ('灰姑娘', '限定角色 · UP', '超级保底 · 累计 100 抽', '海基（歪）', '62 抽', '38 抽'):
                    self.assertIn(word, seen['灰姑娘'])
                self.assertIn('UP 保底继续累计', seen['海基'])
                self.assertNotIn('限定角色 · UP', seen['海基'])
                continue
            self.assertEqual(seen['灰姑娘'][0:3:2], ['灰姑娘', '限定角色 · UP'])
            self.assertEqual(seen['灰姑娘'][-2:], ['超级保底 · 累计 100 抽', '海基 62 抽（歪）+ 灰姑娘 38 抽'])
            self.assertEqual(seen['海基'][-1], 'UP 保底继续累计')
            self.assertNotIn('UP', ' '.join(seen['海基'][:-1]))
            page.pools.pick('' if page.pools.current else '2001')
            self.assertIsNone(page.records.detail)  # 换了内容就收起来

    def test_the_big_card_explains_its_numbers(self):
        from ok.ui.qt.kit.dialogs import Dialog
        self.store.add('1', ROLES+WEAPONS)
        page = self.page()
        if self.NEW:  # 总览自己往下展开
            with patch.object(page.hero, 'open', wraps=page.hero.open) as opened:
                self.click(page.hero, page.hero.rect().center())
            self.assertIn('限定池 UP 占比包含保底', opened.call_args.args[0])
            sheet = page.hero.sheets['all']
            self.settle(lambda: sheet.grow.x > .99, 2)
            words = ' '.join(self.drawn_words(sheet))
            for part in ('限定角色 175 抽 每金 44.7 抽 限定武器 49 抽 每金 46 抽', '折合 35,840 水晶'):
                self.assertIn(part, words)
            self.click(sheet, sheet.rect().center())
            self.settle(lambda: not page.hero.sheets, 2)
            self.assertEqual(page.hero.sheets, {})
            return
        self.click(page.hero, page.hero.rect().center())
        dialog = page.findChild(Dialog)
        words = ' '.join(self.words(dialog))
        self.assertTrue(dialog.isVisible())
        for part in ('限定池 UP 占比包含保底', '限定角色 175 抽 每金 44.7 抽 限定武器 49 抽 每金 46 抽', '折合 35,840 水晶'):
            self.assertIn(part, words)
        dialog.cancel_button.click()
        self.assertFalse(dialog.isVisible())

    def test_saved_picture_leaves_the_uid_out_until_asked(self):
        from src.gacha.poster import Share, draw
        self.store.add('100200300', ROLES+WEAPONS)
        page, out = self.page(), self.store.folder.parent/'图.png'
        page.share.click()
        dialog = page.findChild(Share)
        plain, light = dialog.image, dialog.light.isChecked()
        self.assertEqual(plain, draw(page.summary, light=light))
        dialog.show_uid.setChecked(True)
        self.assertEqual(dialog.image, draw(page.summary, uid='100200300', light=light))
        self.assertNotEqual(dialog.image, plain)
        with patch('src.gacha.poster.QFileDialog.getSaveFileName', side_effect=[(str(out), ''), ('', '')]) as asked, \
                patch('src.gacha.poster.show_toast') as toast:
            dialog.ok_button.click()
            dialog.ok_button.click()  # 第二次在选位置时取消
        self.assertNotIn('100200300', asked.call_args.args[2])  # 文件名里也没有 UID
        self.assertEqual([call.args[1] for call in toast.call_args_list], ['图片已保存'])
        self.assertTrue(out.read_bytes().startswith(b'\x89PNG') and dialog.isVisible())

    def test_picture_switches_update_the_preview(self):
        from ok.ui.qt.kit.theme import theme
        from src.gacha.poster import Share, draw
        from src.gacha.stats import summarize
        self.store.add('100200300', ROLES+WEAPONS)
        page = self.page()
        page.share.click()
        dialog = page.findChild(Share)
        self.assertLessEqual({'显示 UID', '带上 ok-sp 地址', '浅色'}, set(self.words(dialog)))
        light, height = dialog.light.isChecked(), dialog.picture.height()
        self.assertEqual((dialog.show_link.isChecked(), light), (True, not theme.is_dark()))  # 深浅先跟着软件
        dialog.show_link.setChecked(False)
        self.assertLess(dialog.picture.height(), height)
        self.assertEqual(dialog.image, draw(page.summary, show_link=False, light=light))
        dialog.show_link.setChecked(True)
        self.assertEqual(dialog.image, draw(page.summary, light=light))
        dialog.light.setChecked(not light)
        self.assertEqual(dialog.image, draw(page.summary, light=not light))
        empty = summarize([])
        self.assertEqual(draw(empty), draw(empty, show_link=False))

    def test_picture_link_scans_in_both_looks_and_at_half_size(self):
        import cv2
        import numpy as np
        from src.gacha.poster import draw
        from src.gacha.stats import summarize
        if not hasattr(cv2, 'QRCodeDetector'):
            self.skipTest('扫码测试需要带二维码识别的 OpenCV')
        detector = cv2.QRCodeDetector()
        url = 'https://github.com/Xicheng-Z/ok-sp'
        one = summarize(ROLES+WEAPONS)
        many = summarize(pulls('2001', [('灰姑娘', 5, True)]*14)+pulls('3001', [('石中流火之谜', 5, True)]*3))
        for summary, light, link in ((one, False, True), (one, True, False), (many, False, True), (many, True, True)):
            image = draw(summary, show_link=link, light=light)
            pixels = np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.width(), 4)
            full = cv2.cvtColor(pixels, cv2.COLOR_BGRA2BGR)
            for picture in (full, cv2.resize(full, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)):
                with self.subTest(light=light, link=link, size=picture.shape):
                    self.assertEqual(detector.detectAndDecode(picture)[0], url if link else '')

    def test_everything_is_on_one_picture(self):
        """五个卡池都在一张里，互不重叠，也不出边。常驻和首演各占半行，其中一个多出很多时占整行。再多也不分页，太高就存小一点。"""
        from src.gacha.poster import EDGE, WIDE, Poster, draw
        from src.gacha.stats import summarize
        for counts, across, width in (((0, 0, 0, 0, 0), [], 1620), ((1, 0, 0, 0, 0), [2], 1620), ((0, 0, 0, 1, 0), [2], 1620),
                                      ((14, 3, 3, 1, 1), [2, 2, 1, 1, 1], 1620), ((3, 0, 20, 1, 1), [2, 2, 1, 1], 1620),
                                      ((130, 40, 3, 1, 1), [2, 2, 1, 1, 1], 1080)):
            summary = summarize([row for pool, count in zip(POOLS, counts) for row in pulls(pool.id, [('海基', 2, True)]*count)])
            cards, bottom = Poster(summary).cards()
            with self.subTest(counts=counts):
                self.assertEqual([each for *_, each in cards], across)
                self.assertCountEqual([stats.pool.name for stats, *_ in cards],
                                      [stats.pool.name for stats in summary.pools if stats.golds])
                for n, (_, rect, _) in enumerate(cards):
                    self.assertTrue(rect.left() >= EDGE and rect.right() <= WIDE-EDGE and rect.bottom() < bottom)
                    self.assertFalse(any(rect.intersects(other) for _, other, _ in cards[:n]))
                image = draw(summary)
                self.assertEqual(image.width(), width)
                self.assertGreater(image.height()/width*WIDE, bottom)

    def test_every_known_name_fits_the_picture(self):
        from src.gacha import names
        from src.gacha.poster import FIVE, Poster
        from src.gacha.stats import summarize
        weapons = [(name, 64, True) for name in names.FIVE if name.endswith('之谜')]
        roles = [(name, 71, True) for name in names.FIVE if not name.endswith('之谜')]
        cut, say = [], Poster._say

        def saying(poster, text, x, y, pixels, color='text', weight=400, *args, **kwargs):
            wide = say(poster, text, x, y, pixels, color, weight, *args, **kwargs)
            if color == FIVE and wide < poster._wide(text, pixels, weight):
                cut.append(text)
            return wide
        with patch.object(Poster, '_say', saying):
            Poster(summarize(pulls('2001', roles)+pulls('3001', weapons)+pulls('1001', roles)+pulls('1002', weapons))).draw()
        self.assertEqual(cut, [])

    def test_a_letter_stands_beside_each_name_in_the_picture(self):
        """不带游戏图片，头像的位置是名字的第一个字，和页面上一个画法；歪了的不亮。"""
        from src.gacha import poster
        from src.gacha.stats import summarize
        summary = summarize(ROLES+WEAPONS)
        for light in (False, True):
            with patch.object(poster, 'portrait', wraps=poster.portrait) as letters:
                image = poster.draw(summary, light=light)
            self.assertCountEqual([call.args[2].name for call in letters.call_args_list],
                                  [gold.name for gold in summary.golds])
            for call in letters.call_args_list:
                rect, gold = call.args[1:3]
                shade = image.pixelColor(round(rect.center().x()*3), round(rect.y()*3+15)).lightness()  # 字上面的底色
                with self.subTest(light=light, name=gold.name):
                    self.assertEqual(shade < 60 if light else shade > 220, not gold.off)

    def test_a_full_bar_is_grey_first_and_deep_red_after(self):
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QImage, QPainter
        from src.gacha.paint import BARS, SPENT, filled_bar, paint
        from src.gacha.stats import summarize
        gold = summarize(ROLES).pools[0].golds[0]  # 海基 62 歪，再 38 抽出灰姑娘
        image = QImage(200, 8, QImage.Format.Format_RGB32)
        painter = QPainter(image)
        filled_bar(painter, QRectF(0, 0, 200, 8), gold)
        painter.end()
        self.assertEqual([image.pixelColor(x, 4).name() for x in (60, 118, 130, 196)],
                         [paint(SPENT).name()]*2+[paint(BARS['full']).name()]*2)

    def test_every_five_star_is_gold_and_an_up_is_marked(self):
        """名字写成五星的金色，UP 有小标签；列表、卡片和长图都一样。"""
        from src.gacha import board, poster
        from src.look.motion import clock
        self.store.add('1', ROLES+WEAPONS)
        page = self.page()
        expected = sorted([('海基', False), ('灰姑娘', True), ('石中流火之谜', True), ('红蔷薇', True)])

        def drawn():
            """画一遍，记下每个金色的名字，和它后面有没有画 UP 标签。"""
            seen, write, up_mark = [], board.write, board.up_mark

            def writing(painter, rect, text, *args, **kwargs):
                if text in dict(expected) and board.FIVE in (*args, *kwargs.values()):
                    seen.append((text, False))
                return write(painter, rect, text, *args, **kwargs)

            def marking(*args):
                seen[-1] = seen[-1][0], True
                return up_mark(*args)
            with patch.object(board, 'write', writing), patch.object(board, 'up_mark', marking):
                page.records.grab()
            return sorted(seen)
        for look in ('list', 'cards'):
            self.turn(page.look, look)
            self.settle(lambda: not clock.moving and not clock.later, 10)  # 等进场停稳再看，电脑忙时会慢
            self.assertEqual(drawn(), expected)
        with patch.object(poster.Poster, '_say', autospec=True, side_effect=poster.Poster._say) as said:
            poster.draw(page.summary)
        gold = [call.args[1] for call in said.call_args_list if board.FIVE in call.args]  # 名字，后面跟着它的 UP
        self.assertEqual(sorted((name, after == 'UP') for name, after in zip(gold, gold[1:]+['']) if name != 'UP'), expected)

    def test_a_damaged_file_is_reported_and_kept(self):
        self.store.add('1', ROLES)
        path = self.store.folder/'1.json'
        path.write_text('{', 'utf-8')
        page = self.page()
        self.assertEqual((page.what.text(), page.summary.total), ('存在电脑上的记录读不出来', 0))
        self.assertEqual(path.read_text('utf-8'), '{')

    def test_draws_at_every_width_and_rests_afterwards(self):
        from PySide6.QtCore import QVariantAnimation
        from ok.ui.qt.kit.theme import Theme, theme
        before = theme.mode
        self.addCleanup(theme.set_theme, before)
        self.store.add('1', ROLES+WEAPONS)
        page = self.page()
        for mode in (Theme.DARK, Theme.LIGHT):
            theme.set_theme(mode)
            for width in (620, 980, 1700):
                page.resize(width, 700)
                for look in ('cards', 'list'):
                    self.turn(page.look, look)
                    self.settle(seconds=.02)
                    self.assertFalse(page.grab().isNull())
                self.assertLessEqual(page.content.width(), width)
        self.settle()
        running = [a for a in page.findChildren(QVariantAnimation) if a.state() == QVariantAnimation.State.Running]
        self.assertEqual(running, [])
        if self.NEW:
            from src.look.motion import clock
            self.settle(lambda: not clock.moving, 2)
            self.assertFalse(clock.moving)


class NewLookTests(GachaPageTests):
    NEW = True

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from src import look
        cls.enterClassContext(patch.object(look, '_log'))
        cls.addClassCleanup(lambda: look._undo and look.uninstall())
        if not look.install():
            raise AssertionError('新界面没有装上')


if __name__ == '__main__':
    unittest.main()
