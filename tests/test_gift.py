"""每日送礼：合成画面和假页面，不连接游戏。"""
from datetime import datetime, timedelta, timezone
from hashlib import blake2b
from itertools import cycle
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

try:
    import numpy as np
    from src.daily_flow.modules.reward_ui import MENU
    from src.daily_flow.modules import gift, gift_plan as rules, gift_ui as ui
except ModuleNotFoundError as error:
    if error.name not in ('numpy', 'cv2'):
        raise
    np = None
from src.daily_flow.actions import ActionGateway
from src.daily_flow.contracts import ModuleResult, ModuleStatus
from src.daily_flow.failure import note_cause
from src.daily_flow.journal import ARCHIVE_DIR_NAME, ActionJournal, NoPendingJournal
from src.daily_flow.modules.roam import RoamModule
from src.daily_flow.orchestrator import DailyOrchestrator
from src.daily_flow.report import result_rows
from src.log_overlay import translate
from tests.test_daily_flow import FakeModule
from tests.test_daily_flow_estate import load_task
from tests.test_pending_records import Fixture, Kill, daily_record

ZONE = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 26, 8, tzinfo=ZONE)
UID = '100200300'


def card(liked=True, usable=True):
    return ui.Card((111, 892), liked, usable)


def shown(row, today):
    """真的 gift_page，只替换读到的字：角色那一行和今日可赠送。"""
    texts = {ui.TITLE_AREA: '赠送礼物', ui.LEFT_AREA: row, ui.TODAY_AREA: f'今日可赠送：{today}'}
    with patch.object(ui, 'read', lambda frame, task, area, **_: [(texts[area], (0, 0))]):
        return ui.gift_page(np.zeros((1080, 1920, 3), np.uint8), None)


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class GiftPageTests(unittest.TestCase):
    def draw(self, *kinds):
        frame = np.full((1080, 1920, 3), 30, np.uint8)
        for i, kind in enumerate(kinds):
            x = ui.CARD_X + ui.CARD_STEP*i
            frame[927:932, x+12:x+66] = (40, 60, 64) if '灰' in kind else (70, 150, 190)
            if '爱' in kind:
                frame[866:884, x+14:x+38] = (110, 110, 245)
        return frame

    def test_cards_stop_at_the_first_empty_slot(self):
        found = ui.cards(self.draw('爱', '', '灰'))
        self.assertEqual([(c.liked, c.usable) for c in found], [(True, True), (False, True), (False, False)])
        self.assertEqual([c.point[0] for c in found], [111, 206, 301])
        self.assertEqual(ui.cards(self.draw()), ())

    def test_choose_only_takes_liked_gifts_unless_allowed(self):
        page = ui.GiftPage(3, 12, (card(False), card(True, False)))
        self.assertEqual(ui.choices(page, False), [])
        self.assertEqual(ui.choices(page, True), [page.cards[0]])
        self.assertEqual(ui.choices(ui.GiftPage(3, 12, (card(True, False),)), True), [])

    def count(self, text='', framed=False, light=30, shift=0):
        """第一格右下角的数字，如「2/3」；framed 时有选中的米白色边框，light 是数字后面的亮度。"""
        frame, shapes = np.full((1080, 1920, 3), 30, np.uint8), ui._strokes()
        frame[896:928, 78:148] = light
        if framed:
            frame[855:930, 151:154] = 205
        if text:
            slash = 122 + shift - 13*(len(text)-3)
            for x, y, shape in ((slash, 904, shapes[:, 42:]), *((slash-13 if i == 0 else slash+10+13*(i-2), 904, shapes[:, 14*int(n)-14:14*int(n)])
                                                              for i, n in enumerate(text) if n != '/')):
                frame[y:y+25, x:x+shape.shape[1]][shape > 110] = 250
        return ui.picked(frame, card())

    def test_count_is_read_from_the_strokes(self):
        for text, expected in (('1/3', (1, False)), ('2/3', (2, False)), ('3/3', (3, True)), ('1/1', (1, True)),
                               ('1/12', (1, False)), ('2/231', (2, False))):
            for light, shift in ((30, 0), (150, -4), (185, 4)):
                self.assertEqual(self.count(text, True, light, shift), ui.Picked(*expected), (text, light, shift))

    def test_nothing_selected_is_not_the_same_as_unreadable(self):
        self.assertEqual(self.count(), ui.Picked(0, False))
        self.assertIsNone(self.count(framed=True))   # 边框说明点上了，件数却看不清

    def test_selected_row_needs_both_gold_lines(self):
        frame = np.full((1080, 1920, 3), 40, np.uint8)
        frame[570:573, 1030:1250] = (90, 160, 210)
        self.assertFalse(ui.row_selected(frame, 600))
        frame[625:628, 1030:1250] = (90, 160, 210)
        self.assertTrue(ui.row_selected(frame, 600))

    def test_prompt_must_name_the_same_person(self):
        def read(text):
            return lambda frame, task, area, **_: ([(text, (0, 0))] if area == ui.PROMPT_AREA else [('确认', (1130, 644))])
        for text, expected in (('是否返回事务所，向甲赠送礼物？', (1130, 644)), ('是否返回事务所，向乙赠送礼物？', None),
                               ('是否购买礼物？', None)):
            with patch.object(ui, 'read', read(text)):
                self.assertEqual(ui.prompt(None, None, '甲'), expected)

    def test_banner_is_read_as_one_line(self):
        """淡入时一句话会分成两截，先后不定；零星的一两个字不算。"""
        busy = '阿芙已被任务占用，请取消任务追踪后再试'
        for boxes, expected in ([(busy, 965)], busy), ([(busy[8:], 1060), (busy[:8], 850)], busy), ([('3', 900)], ''), ([], ''):
            with patch.object(ui, 'read', lambda *_: [(text, (x, 159)) for text, x in boxes]):
                self.assertEqual(ui.banner(None, None), expected)

    def test_occupied_must_name_the_same_person(self):
        busy = '阿芙已被任务占用，请取消任务追踪后再试'
        self.assertTrue(ui.occupied(busy, '阿芙'))
        for text, name in ((busy, '法索'), ('阿芙暂时无法赠礼', '阿芙'), ('已被任务占用', '阿芙'), ('', '阿芙')):
            self.assertFalse(ui.occupied(text, name))

    def test_gift_page_needs_title_and_both_counts(self):
        texts = {ui.TITLE_AREA: '赠送礼物', ui.LEFT_AREA: '2/3(+0)', ui.TODAY_AREA: '今日可赠送：11'}
        read = lambda frame, task, area, **_: [(texts[area], (0, 0))] if texts[area] else []
        with patch.object(ui, 'read', read):
            page = ui.gift_page(self.draw('爱'), None)
            self.assertEqual((page.left, page.today, len(page.cards)), (2, 11, 1))
            for area, bad in ((ui.TITLE_AREA, '侧写'), (ui.LEFT_AREA, '2'), (ui.LEFT_AREA, '4/3'),
                              (ui.TODAY_AREA, '')):
                with patch.dict(texts, {area: bad}):
                    self.assertIsNone(ui.gift_page(self.draw('爱'), None))

    def test_extra_chances_in_the_brackets_are_taken_off(self):
        for row, left in (('3/3(+0)', 3), ('3/30(+0)', 3), ('1/3', 1), ('3/3(+1)', 2), ('1/3(+1)', 0), ('1/3（+1）', 0),
                          ('4/3(+1)', 3), ('0/3(+1)', -1)):
            self.assertEqual(shown(row, 9), ui.GiftPage(left, 9, ()), row)
        for row in ('1/3(+D)', '1/3(+', '4/3(+0)'):  # 括号没读清就当这一页还没看清
            self.assertIsNone(shown(row, 9), row)


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class ShopPageTests(unittest.TestCase):
    """假 OCR：按画面坐标给文字，读哪一块就只看见哪一块里的。"""

    def task(self, *words):
        def read(frame, task, area, **_):
            x0, y0, x1, y1 = area
            return [(text, (x, y)) for text, x, y in words if x0 <= x < x1 and y0 <= y < y1]
        return patch.object(ui, 'read', read)

    def test_goods_join_two_line_names_and_ignore_the_coin_icon(self):
        title = ('内幕交换', 157, 78)
        with self.task(title, ('010000', 148, 394), ('永生花束', 146, 465), ('©2000', 545, 697),
                       ('《科学前沿（合订', 550, 762), ('本）》', 545, 780), ('没有价格', 744, 465)):
            self.assertEqual(ui.goods(None, None), ((rules.Good('永生花束', 10000), (146, 284)),
                                                    (rules.Good('科学前沿合订本', 2000), (545, 587))))
        with self.task(('010000', 148, 394), ('永生花束', 146, 465)):
            self.assertEqual(ui.goods(None, None), ())  # 不在内幕交换

    def test_stock_needs_the_name_and_the_count(self):
        page = [('道具详情', 543, 246), ('大耳兔奶糖', 908, 311), ('当前拥有数量', 646, 596), ('12', 646, 630)]
        with self.task(*page):
            self.assertEqual(ui.stock(None, None), ui.Stock('大耳兔奶糖', 12))
        for missing in range(4):
            with self.task(*page[:missing], *page[missing+1:]):
                self.assertIsNone(ui.stock(np.zeros((652, 730, 3), np.uint8), None))

    def test_stock_reads_the_number_alone_only_when_missing(self):
        import cv2
        frame = np.zeros((652, 730, 3), np.uint8)
        page = [('道具详情', 543, 246), ('大耳兔奶糖', 908, 311), ('当前拥有数量', 646, 596)]
        task = Mock()
        read = task.executor.ocr_lib.return_value.ocr
        for digits in ('0', '7', '10', '23'):
            frame.fill(0)
            for i, digit in enumerate(digits):
                x = 646 - 8*len(digits) + 16*i
                cv2.putText(frame, digit, (x, 639), cv2.FONT_HERSHEY_SIMPLEX, .75, (240, 240, 240), 2)
            with self.task(*page):
                read.return_value = [[(digits, .98)]]
                self.assertEqual(ui.stock(frame, task), ui.Stock('大耳兔奶糖', int(digits)))
                self.assertFalse(read.call_args.kwargs['det'])
                for result in ([], [(digits, .89)], [('?', .99)], [('0', .99), ('1', .99)]):
                    read.return_value = [result]
                    self.assertIsNone(ui.stock(frame, task))
        with self.task(*page):
            read.return_value = [[('0', .99)]]
            self.assertIsNone(ui.stock(frame, task))  # 两位只认出一位
        frame[630, 637:655] = 240  # 缩放后两位的笔画相连
        with self.task(*page):
            read.return_value = [[('23', .99)]]
            self.assertEqual(ui.stock(frame, task).owned, 23)
        read.reset_mock()
        with self.task(*page, ('12', 646, 630)):
            self.assertEqual(ui.stock(frame, task).owned, 12)
        with self.task(*page, ('?', 646, 630)):
            self.assertIsNone(ui.stock(frame, task))
        read.assert_not_called()

    def test_order_reads_name_count_total_and_confirm(self):
        page = [('道具详情', 543, 290), ('永生花束', 897, 352), ('兑换数量：3', 911, 591), ('30000', 1356, 591),
                ('确认', 1130, 764)]
        with self.task(*page):
            self.assertEqual(ui.order(None, None), ui.Order('永生花束', 3, 30000, (1130, 764)))
        for missing in range(5):
            with self.task(*page[:missing], *page[missing+1:]):
                self.assertIsNone(ui.order(None, None))

    def test_received_page_allows_one_misread_character(self):
        title = ('已获得', 960, 232)
        for hint, seen in (('点击空白区域关闭', True), ('点击空自区域关闭', True), ('点击空自区城关闭', False),
                           ('点击空白区域', False)):
            with self.subTest(hint), self.task(title, (hint, 960, 990)):
                self.assertEqual(ui.received(None, None), seen)
        with self.task(('点击空白区域关闭', 960, 990)):
            self.assertFalse(ui.received(None, None))

    def test_the_line_beside_the_icon_is_not_part_of_an_option(self):
        """落地窗前「对话」常读成「|对话」。只去掉两头的竖线，多了别的字或有两个仍然不认。"""
        read = lambda *words: self.task(*((text, 1070, 524+76*i) for i, text in enumerate(words)))
        for word in ('对话', '|对话', '丨对话', '｜对话'):
            with self.subTest(word=word), read('互动', word):
                self.assertEqual(ui.find(None, None, ui.OPTIONS_AREA, '对话'), (1070, 600))
        for words in (('互动',), ('对话', '|对话'), ('结束对话',)):
            with self.subTest(words=words), read(*words):
                self.assertIsNone(ui.find(None, None, ui.OPTIONS_AREA, '对话'))

    def test_maxed_people_have_no_progress(self):
        with self.task(('(400/1200)', 685, 440)):
            self.assertEqual(ui.progress(None, None), (400, 1200))
        with self.task():
            self.assertIsNone(ui.progress(None, None))


def person(*cards_, left=3, today=12, owned=None, level=(1, 300), visits=99, missing=0, selectable=True):
    """去过 visits 次以后被任务占用；第 missing 次传送后不在，selectable 表示能否选中对话。"""
    return SimpleNamespace(page=ui.GiftPage(left, today, cards_), owned=sum(c.liked for c in cards_) if owned is None else owned,
                           level=level, visits=visits, missing=missing, selectable=selectable)


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class GiftRunTests(unittest.TestCase):
    options = ()  # 传送后读到的选项，没有「对话」时写进说明

    def play(self, people, coins=0, **config):
        """people: {名字: person}，按角色列表的顺序。每个格子一件；一枚币买一件喜欢的。

        self.visited 是对谁点过「赠礼」，点几次记几次；self.status 是这一项的结果。"""
        run = gift.GiftRun(Mock(), Mock(), Mock(), Mock(), rules.settings(config))
        names, self.visited, self.asked, now, place = list(people), [], [], [], ['世界']
        clock, busy = iter(range(100_000)), lambda: self.visited.count(now[0]) > people[now[0]].visits

        def go(to, *allowed):
            self.assertIn(place[0], allowed)
            place[0] = to

        def pick(accept, target=None):
            go('同谋页', '同谋页')
            now[:] = [next((name for name in names if accept(name)), None)]
            return now[0]

        def likes(name):
            go('道具说明', '同谋页')
            return [ui.Stock('喜欢的', people[name].owned)]

        def restock(liked, need):
            nonlocal coins
            go('同谋页', '道具说明')
            self.asked.append((now[0], need))
            got = min(need, coins)
            coins -= got
            them = people[now[0]]
            them.page = ui.GiftPage(them.page.left, them.page.today, (card(),)*got + them.page.cards)
            return got, '' if got == need else '钱不够'

        def click(name, point):
            if name == 'invite':
                go('同谋页', '同谋页')
                self.visited.append(now[0])
            elif name == 'confirm':
                go('世界', '同谋页')

        def find(frame, task, area, text):
            if text == '对话' and self.visited.count(now[0]) == people[now[0]].missing:
                return None
            return 1, 1

        def press(keys, *_):
            if keys != ('f',):
                return  # 没看到人时走几步
            self.assertNotEqual(self.visited.count(now[0]), people[now[0]].missing)
            self.assertTrue(people[now[0]].selectable)
            if place[0] == '世界':
                go('对话', '世界')
            else:
                go('送礼页', '对话')

        def give(name, page, cards, want):
            self.assertEqual(place, ['送礼页'])
            count, rest = min(want, len(cards)), list(page.cards)
            run.given[name] = run.given.get(name, 0) + count
            for sent in cards[:count]:
                rest.remove(sent)
            people[name].page = ui.GiftPage(page.left-count, page.today-count, tuple(rest))
            return people[name].page
        run.pick, run.likes, run.restock, run.click, run.give = pick, likes, restock, click, give
        run.frame, run.retreat = Mock(), lambda: place == ['世界']
        run.task.in_world = lambda frame, mode: place == ['世界']
        run.native.activity_keys.side_effect = press
        run.open_companions = lambda: go('同谋页', '世界', '同谋页')
        run.close_likes = lambda name: go('同谋页', '道具说明')
        run.leave = lambda: go('世界', '同谋页', '送礼页')
        task, journal = Mock(config=config), Mock(assert_clear=Mock(), has_pending=lambda: False)
        task.executor.interaction.foreground_input.return_value.hwnd_window.visible_monitors = []
        with patch.multiple(ui, progress=lambda *_: people[now[0]].level, companion=lambda *_: now[0],
                            prompt=lambda *_: None if busy() else (1130, 644),
                            banner=lambda *_: f'{now[0]}已被任务占用，请取消任务追踪后再试' if busy() else '',
                            find=find, row_selected=lambda *_: people[now[0]].selectable, gift_page=lambda *_: people[now[0]].page,
                            read=lambda *_: [(text, (1070, 524)) for text in self.options]), \
                patch.object(gift, 'monotonic', lambda: next(clock)/10), patch.object(gift, 'GiftRun', lambda *_: run):
            result = gift.GiftModule().run(task, Mock(assert_valid=Mock()), Mock(journal=journal))
        self.status = result.status
        self.assertEqual((place, result.returned_home), (['世界'], True), result.note)
        return run.given, result.note

    def pick(self, names, accept, target=None, cells=None):
        """角色列表：点哪一格就显示谁，空格子没有变化。返回 (选中的人, 点过的格子)。"""
        run = gift.GiftRun(Mock(), Mock(), Mock(), Mock(), rules.settings({}))
        run.cells, shown, clicked, clock = dict(cells or {}), [None], [], iter(range(10_000))

        def click(name, point):
            if name == 'person':
                clicked.append(ui.CELLS.index(point))
                shown[0] = names[clicked[-1]] if clicked[-1] < len(names) else shown[0]
        run.frame, run.click = Mock(), click
        with patch.object(ui, 'roster', lambda *_: (1, 1)), patch.object(ui, 'roster_name', lambda *_: shown[0]), \
                patch.object(ui, 'companion', lambda *_: shown[0]), patch.object(gift, 'monotonic', lambda: next(clock)/10):
            return run.pick(accept, target), list(dict.fromkeys(clicked))

    def visit(self, *answers, shown='甲'):
        """每点一次「赠礼」，画面依次怎么回应：位置是弹窗里的「确认」，文字是顶部提示，None 是没反应。

        shown 是点完以后同谋页上的人。返回 (停下的原因, 跳过的人, 点过什么)。"""
        run, clicked, clock = gift.GiftRun(Mock(), Mock(), Mock(), Mock(), rules.settings({})), [], iter(range(10_000))
        run.frame, run.click = Mock(), lambda name, point: clicked.append(name)
        run.task.in_world.return_value = False
        answer = lambda kind: found if isinstance(found := answers[clicked.count('invite')-1], kind) else None
        with patch.multiple(ui, prompt=lambda *_: answer(tuple), banner=lambda *_: answer(str) or '',
                            companion=lambda *_: shown, find=lambda *_: None), \
                patch.object(gift, 'monotonic', lambda: next(clock)/10):
            try:
                self.assertIsNone(run.visit('甲'))
                return '', run.refused, clicked
            except RuntimeError as error:
                return str(error), run.refused, clicked

    def test_talk_uses_the_current_row_and_checks_the_last_scroll(self):
        for needed in (0, 4, 6, 8, 9, None):
            with self.subTest(needed=needed):
                run = gift.GiftRun(Mock(), Mock(), Mock(), Mock(), rules.settings({}))
                clock, frames = iter(range(1000)), iter(range(1000))
                run.frame = lambda: next(frames)
                run.click = Mock()
                run.open_companions = Mock()

                def find(frame, task, area, text):
                    if text == '赠送礼物':
                        return 1500, 640
                    if frame < 4:
                        return 1120, 540
                    if needed == 0 and frame < 9:  # 列表滑动时暂时没读到「对话」
                        return None
                    if needed is not None:
                        return 1120, 610

                def selected(frame, y, area=ui.OPTIONS_AREA):
                    if area == ui.TALK_AREA:
                        return True
                    self.assertEqual(y, 610)
                    return run.native.option_scroll.call_count == needed

                with patch.object(gift, 'monotonic', lambda: next(clock)*.55), \
                        patch.multiple(ui, prompt=lambda *_: (1130, 644), find=find, row_selected=selected,
                                       gift_page=lambda *_: '送礼页'):
                    if needed in (9, None):
                        self.assertIsNone(run.visit('甲'))
                        self.assertEqual(run.refused, {'甲': '给甲送礼时没能选中「对话」'})
                        run.open_companions.assert_called_once_with()
                        run.native.activity_keys.assert_not_called()
                    else:
                        self.assertEqual(run.visit('甲'), '送礼页')
                        run.open_companions.assert_not_called()
                        self.assertEqual(run.native.activity_keys.call_count, 2)
                self.assertEqual(run.native.option_scroll.call_count, min(needed or 0, 8))

    def teleport(self, world_at, talk_at=None, resumed_at=None, selectable=True, across=False, options=(), away=()):
        """先闪过大世界，再加载到 world_at 秒。每张新画面用时四分之一秒。

        across：人在沙盘对面，往左前走半秒后才读到「对话」；options 是传送后读到的别的选项；
        away 是又离开大世界的几段时间，也可以写成走到哪一段时离开。"""
        run = gift.GiftRun(Mock(), Mock(), Mock(), Mock(), rules.settings({}))
        seconds, sway = 0, cycle((0, 11))

        def frame():
            nonlocal seconds
            seconds += .25
            run.gate.resumed = seconds == resumed_at
            return seconds

        def find(frame, task, area, text):
            if talk_at is not None and frame >= talk_at:
                return 1069 + (next(sway) if text == '对话' else 0), 540  # 读「对话」的框左右跳

        def press(keys, duration, guard, release_when=None):
            nonlocal seconds, talk_at
            if keys == ('w', 'a') and across:
                talk_at = seconds+.5
            if keys in away:
                gone.append((seconds+.4, seconds+90))
            end = seconds+duration
            while release_when and seconds < end and not release_when():
                seconds += .05

        run.looked = []  # 等满以后看旁边选项的那几张画面
        gone = [part for part in away if type(part[0]) is not str]
        run.native.activity_keys.side_effect = run.native.run.side_effect = press
        run.frame, run.click, run.open_companions = frame, Mock(), Mock()
        run.task.in_world = lambda frame, mode: (frame < 2 or frame >= world_at) and not any(a <= frame < b for a, b in gone)
        with patch.object(gift, 'monotonic', lambda: seconds), \
                patch.multiple(ui, prompt=lambda *_: (1130, 644), find=find, row_selected=lambda *_: selectable,
                               read=lambda frame, *_: run.looked.append(frame) or [(text, (1070, 524)) for text in options],
                               gift_page=lambda *_: '送礼页'):
            try:
                result = run.visit('甲')
            except RuntimeError as error:
                result = error
        return result, run, seconds

    def test_slow_loading_does_not_cost_a_visit(self):
        for talk_at in (35, 44):
            result, run, _ = self.teleport(35, talk_at)
            self.assertEqual(result, '送礼页')
            self.assertEqual(run.native.activity_keys.call_count, 2)
            run.open_companions.assert_not_called()

    def test_only_continuous_world_frames_count_after_teleport(self):
        for resumed, expected in ((None, 45), (40, 50)):
            result, run, seconds = self.teleport(35, resumed_at=resumed)
            self.assertIsNone(result)
            self.assertTrue(expected+5 <= seconds < expected+7, seconds)  # 走几步再看，共 5 秒多
            run.open_companions.assert_called_once_with()
            self.assertEqual(self.moves(run), [(('w', 'd'), 1.2), (('w', 'a'), 2.)])
            self.assertEqual(run.refused, {'甲': '传送后没看到甲，可能在做任务'})
            run.native.option_scroll.assert_not_called()

    def moves(self, run):
        return [call.args[:2] for name, *_, call in ((call[0], call) for call in run.native.mock_calls)
                if name in ('run', 'activity_keys')]

    def test_does_not_walk_off_the_world_page(self):
        """等满 10 秒后刚好又读盘：没有选项不算人不在，回到大世界再等一次。"""
        _, run, _ = self.teleport(5)
        away = [(run.looked[0], run.looked[0]+5)]
        result, run, seconds = self.teleport(5, away=away)
        self.assertIsNone(result)
        self.assertEqual(self.moves(run), [(('w', 'd'), 1.2), (('w', 'a'), 2.)])
        self.assertGreater(seconds, 30)
        result, run, _ = self.teleport(5, talk_at=away[0][1]+2, away=away)
        self.assertEqual((result, self.moves(run)), ('送礼页', [(('f',), .06), (('f',), .06)]))

    def test_leaving_the_world_ends_the_walk(self):
        """走到一半离开大世界：马上松键，第一段就离开的不再走第二段。"""
        for leg, moves in ((('w', 'd'), 1), (('w', 'a'), 2)):
            with self.subTest(leg=leg):
                result, run, seconds = self.teleport(5, away=[leg])
                self.assertIsNone(result)
                self.assertEqual([keys for keys, _ in self.moves(run)], [('w', 'd'), ('w', 'a')][:moves])
                self.assertLess(seconds, 21)
                self.assertEqual(run.refused, {'甲': '传送后没看到甲，可能在做任务'})

    def test_walks_round_the_sand_table_to_the_other_side(self):
        """二楼沙盘旁：传送后一个选项也没有，绕到对面才读到「对话」。别处已经有选项时不走。"""
        result, run, seconds = self.teleport(5, across=True)
        self.assertEqual(result, '送礼页')
        self.assertEqual(self.moves(run), [(('w', 'd'), 1.2), (('w', 'a'), 2.), (('f',), .06), (('f',), .06)])
        self.assertLess(seconds, 20)
        run.open_companions.assert_not_called()
        self.assertFalse(run.refused)
        result, run, _ = self.teleport(5, across=True, options=('互动', '十万个为什么'))
        self.assertIsNone(result)
        self.assertFalse(self.moves(run))
        self.assertEqual(run.refused, {'甲': '传送后没看到甲，旁边的选项是「互动、十万个为什么」'})

    def test_loading_and_selection_share_the_same_minute(self):
        result, run, seconds = self.teleport(55)
        self.assertIsInstance(result, RuntimeError)
        self.assertEqual(note_cause(result).reason, '传送后没看到甲的互动选项')
        self.assertTrue(60 <= seconds < 61, seconds)
        self.assertFalse(run.refused)
        run.open_companions.assert_not_called()
        run.native.activity_keys.assert_not_called()
        result, run, seconds = self.teleport(55, 59, selectable=False)
        self.assertIsNone(result)
        self.assertTrue(60 <= seconds < 61, seconds)
        run.native.activity_keys.assert_not_called()
        run.open_companions.assert_called_once_with()

    def test_an_occupied_person_is_not_clicked_again(self):
        busy = '甲已被任务占用，请取消任务追踪后再试'
        for answers in ((busy,), (None, busy)):  # 第二种：头一次点击没反应
            self.assertEqual(self.visit(*answers), ('', {'甲': '甲被任务占用'}, ['invite']*len(answers)))

    def test_no_prompt_for_another_reason_is_tried_again_before_moving_on(self):
        missing, other = '没有弹出向甲送礼的提示', '乙已被任务占用，请取消任务追踪后再试'
        for answers, reason in (((None, None, None), missing), ((None, '现在不能赠礼', None), missing + '，画面显示「现在不能赠礼」'),
                                ((other, None, None), f'{missing}，画面显示「{other}」')):
            with self.subTest(reason):
                self.assertEqual(self.visit(*answers), ('', {'甲': reason}, ['invite']*3))
        self.assertEqual(self.visit(None, (1130, 644)), ('传送后没看到甲的互动选项', {}, ['invite', 'invite', 'confirm']))

    def test_stops_when_his_page_is_gone(self):
        for shown in (None, '乙'):
            self.assertEqual(self.visit(None, None, None, shown=shown)[:2], ('没有弹出向甲送礼的提示', {}))

    def test_pick_goes_down_the_list_and_remembers_the_cell(self):
        names = ['甲', '乙', '丙']
        self.assertEqual(self.pick(names, lambda name: name != '甲'), ('乙', [0, 1]))
        self.assertEqual(self.pick(names, lambda name: name == '丙', '丙', {'丙': 2}), ('丙', [2]))
        self.assertEqual(self.pick(names, lambda name: name == '丙', '丙', {'丙': 1}), ('丙', [1, 0, 2]))
        self.assertEqual(self.pick(names, lambda name: name == '丁', '丁'), (None, [0, 1, 2, 3]))

    def test_default_buys_what_is_missing_and_gives_three(self):
        given, _ = self.play({'甲': person(card()), '乙': person()}, coins=99)
        self.assertEqual((given, self.asked, self.visited), ({'甲': 3}, [('甲', 2)], ['甲', '甲']))

    def test_buys_only_what_can_still_be_given_today(self):
        for left, today, bought in ((3, 12, 3), (1, 10, 1), (3, 2, 2), (0, 9, 0), (3, 0, 0)):
            given, note = self.play({'甲': person(left=left, today=today)}, coins=99)
            with self.subTest(left=left, today=today):
                self.assertEqual(self.asked, [('甲', bought)] if bought else [])
                self.assertEqual(given, {'甲': bought} if bought else {})
        self.assertIn('今天总共能送的次数已用完', note)

    def test_running_again_the_same_day_buys_nothing(self):
        people = {'甲': person(), '乙': person()}
        self.play(people, coins=99)
        given, note = self.play(people, coins=99)
        self.assertEqual((given, self.asked, self.visited), ({}, [], ['甲']))
        self.assertIn('甲今天已送过', note)
        people['甲'].page = shown('1/3(+1)', 9)  # 今天多给的 1 次不是还没送的 1 件
        given, note = self.play(people, coins=99)
        self.assertEqual((given, self.asked, self.visited), ({}, [], ['甲']))
        self.assertIn('甲今天已送过', note)

    def test_enough_in_the_bag_or_buying_off_never_opens_the_shop(self):
        given, _ = self.play({'甲': person(card(), card(), card())}, coins=99)
        self.assertEqual((given, self.asked, self.visited), ({'甲': 3}, [], ['甲']))
        given, _ = self.play({'甲': person(card())}, coins=99, **{rules.BUY: False})
        self.assertEqual((given, self.asked), ({'甲': 1}, []))

    def test_people_without_gifts_are_skipped_without_a_trip(self):
        given, note = self.play({'甲': person(card(False)), '乙': person(card(), card())}, **{rules.BUY: False})
        self.assertEqual((given, self.visited), ({'乙': 2}, ['乙']))
        self.assertIn('甲没有喜欢的礼物', note)

    def test_stops_shopping_once_the_money_runs_out(self):
        given, note = self.play({'甲': person(), '乙': person(), '丙': person(card())}, coins=0)
        self.assertEqual((given, self.asked, self.visited), ({'丙': 1}, [('甲', 3)], ['甲', '丙']))
        self.assertIn('钱不够', note)

    def test_any_gift_still_visits(self):
        given, _ = self.play({'甲': person(card(False))}, **{rules.BUY: False, rules.ANY: True})
        self.assertEqual(given, {'甲': 1})
        for coins, others in ((99, 0), (1, 2), (0, 2)):  # 要买时先买喜欢的，买不够才拿不喜欢的凑
            given, _ = self.play({'甲': person(card(False), card(False))}, coins=coins, **{rules.ANY: True})
            self.assertEqual((given, self.asked), ({'甲': 3 if coins else 2}, [('甲', 3)]))

    def test_chosen_people_in_the_chosen_order(self):
        people = {name: person(card(), card(), card()) for name in '甲乙丙'}
        given, note = self.play(people, **{rules.ONLY: ['丙', '丁', '甲'], rules.SKIP: ['甲']})
        self.assertEqual((given, self.visited), ({'丙': 3}, ['丙']))
        self.assertIn('角色列表里没有丁', note)
        self.play(people, **{rules.ONLY: ['丙', '甲']})
        self.assertEqual(self.visited, ['丙', '甲'])

    def test_skipped_and_maxed_people_do_not_use_up_the_quota(self):
        people = {'甲': person(card()), '乙': person(card(), level=None), '丙': person(card()), '丁': person(card())}
        given, note = self.play(people, **{rules.SKIP: ['甲'], rules.BUY: False})
        self.assertEqual(given, {'丙': 1})
        self.assertIn('乙没有默契进度，按已满级跳过', note)

    def test_the_next_person_takes_the_place_of_an_occupied_one(self):
        """12-25 实录：第一个人被任务占用，整项停下，当天一件都没送。"""
        given, note = self.play({'甲': person(visits=0), '乙': person()}, coins=99)
        self.assertEqual((given, self.asked, self.visited), ({'乙': 3}, [('乙', 3)], ['甲', '乙', '乙']))
        self.assertEqual((self.status, note), (ModuleStatus.COMPLETED, '已送乙 3 件；甲被任务占用，改送给乙'))
        bag = lambda **more: person(card(), card(), card(), **more)
        given, note = self.play({'甲': bag(), '乙': bag(visits=0), '丙': bag(), '丁': bag()}, **{rules.PEOPLE: 2})
        self.assertEqual((given, self.visited), ({'甲': 3, '丙': 3}, ['甲', '乙', '丙']))
        self.assertIn('乙被任务占用，改送给丙', note)

    def test_chosen_people_are_never_replaced(self):
        people = {'甲': person(visits=0), '乙': person(), '丙': person()}
        given, note = self.play(people, coins=99, **{rules.ONLY: ['甲', '丙']})
        self.assertEqual((given, self.asked, self.visited), ({'丙': 3}, [('丙', 3)], ['甲', '丙', '丙']))
        self.assertEqual((self.status, note), (ModuleStatus.PARTIAL, '已送丙 3 件；甲被任务占用'))
        _, note = self.play(people, coins=99, **{rules.ONLY: ['甲']})
        self.assertEqual((self.status, note), (ModuleStatus.FAILED, '甲被任务占用'))

    def test_missing_after_teleport_is_replaced_if_possible(self):
        for extra in (True, False):
            people = {name: person(card(), card(), card()) for name in ('甲乙丙丁' if extra else '甲乙丙')}
            people['丙'].missing = 1
            given, note = self.play(people, **{rules.PEOPLE: 3})
            self.assertEqual(self.visited, list(people))
            self.assertEqual(given, {name: 3 for name in people if name != '丙'})
            self.assertEqual(self.status, ModuleStatus.COMPLETED if extra else ModuleStatus.PARTIAL)
            self.assertIn('传送后没看到丙，可能在做任务', note)
            self.assertEqual('改送给丁' in note, extra)
            if not extra:
                self.assertEqual(note_cause(note).reason, '传送后没看到丙，可能在做任务')

    def test_other_options_are_named_when_there_is_no_talk(self):
        self.options = '互动', '十万个为什么'
        reason = '传送后没看到甲，旁边的选项是「互动、十万个为什么」'
        given, note = self.play({'甲': person(missing=1), '乙': person(card())}, **{rules.EACH: 1})
        self.assertEqual((given, self.status), ({'乙': 1}, ModuleStatus.COMPLETED))
        self.assertIn(reason+'，改送给乙', note)
        self.assertEqual(note_cause(reason).reason, reason)

    def test_missing_after_buying_leaves_the_purchase_in_the_bag(self):
        people = {'甲': person(card(), missing=2), '乙': person(), '丙': person(card(), card(), card())}
        given, note = self.play(people, coins=99)
        self.assertEqual((given, self.asked, self.visited), ({'甲': 1, '丙': 3}, [('甲', 2)], ['甲', '甲', '丙']))
        self.assertEqual(len(people['甲'].page.cards), 2)
        self.assertIn('传送后没看到甲，可能在做任务，改送给丙', note)
        self.assertEqual(self.status, ModuleStatus.COMPLETED)

    def test_two_consecutive_talk_failures_stop_before_the_third_person(self):
        for first in (person(missing=1), person(selectable=False)):
            for second in (person(missing=1), person(selectable=False)):
                given, note = self.play({'甲': first, '乙': second, '丙': person()}, coins=99)
                self.assertEqual((given, self.asked, self.visited), ({}, [], ['甲', '乙']))
                self.assertEqual(self.status, ModuleStatus.FAILED)
                self.assertEqual(note_cause(note).reason, '连续两人没能对话，停止送礼')
                for name, who in (('甲', first), ('乙', second)):
                    reason = f'传送后没看到{name}，可能在做任务' if who.missing else f'给{name}送礼时没能选中「对话」'
                    self.assertIn(reason, note)
                    self.assertEqual(note_cause(reason).reason, reason)

    def test_successful_talk_breaks_the_streak(self):
        people = {'甲': person(selectable=False), '乙': person(card()), '丙': person(missing=1), '丁': person(card())}
        given, note = self.play(people, **{rules.PEOPLE: 2, rules.EACH: 1})
        self.assertEqual((given, self.visited, self.status), ({'乙': 1, '丁': 1}, list(people), ModuleStatus.COMPLETED))
        self.assertIn('给甲送礼时没能选中「对话」', note)
        self.assertIn('传送后没看到丙，可能在做任务', note)

    def test_occupied_prompt_is_not_a_second_talk_failure(self):
        people = {'甲': person(missing=1), '乙': person(visits=0), '丙': person(selectable=False), '丁': person(card())}
        given, note = self.play(people, **{rules.EACH: 1})
        self.assertEqual((given, self.visited, self.status), ({'丁': 1}, list(people), ModuleStatus.COMPLETED))
        self.assertIn('乙被任务占用', note)

    def test_everyone_occupied_is_a_failure_that_names_them_all(self):
        given, note = self.play({'甲': person(visits=0), '乙': person(visits=0)}, coins=99)
        self.assertEqual((given, self.asked, self.visited), ({}, [], ['甲', '乙']))
        self.assertEqual((self.status, note), (ModuleStatus.FAILED, '甲被任务占用；乙被任务占用；角色列表里没有更多人'))

    def test_nothing_more_is_bought_when_the_bought_gifts_could_not_be_given(self):
        people = {'甲': person(card(), visits=1), '乙': person(), '丙': person(card(), card(), card())}
        given, note = self.play(people, coins=99)
        self.assertEqual((given, self.asked, self.visited), ({'甲': 1, '丙': 3}, [('甲', 2)], ['甲', '甲', '丙']))
        self.assertIn('甲被任务占用，改送给丙', note)

    def test_the_replacement_already_had_his_gifts_today(self):
        given, note = self.play({'甲': person(visits=0), '乙': person(left=0, today=9)}, coins=99)
        self.assertEqual((given, self.status, note), ({}, ModuleStatus.SKIPPED_NO_WORK, '甲被任务占用；乙今天已送过'))

    def test_gifts_given_by_hand_count(self):
        given, _ = self.play({'甲': person(card(), card(), card(), left=2, today=11)}, **{rules.EACH: 2})
        self.assertEqual(given, {'甲': 1})
        given, note = self.play({'甲': person(card(), left=0, today=9), '乙': person(card())})
        self.assertEqual((given, self.visited), ({}, ['甲']))
        self.assertIn('今天已送过', note)

    def test_stops_when_the_day_is_used_up_or_nobody_is_left(self):
        given, _ = self.play({'甲': person(card(), card(), today=1), '乙': person(card())}, **{rules.PEOPLE: 2, rules.BUY: False})
        self.assertEqual((given, self.visited), ({'甲': 1}, ['甲']))
        _, note = self.play({'甲': person(card(False))}, **{rules.PEOPLE: 4, rules.BUY: False})
        self.assertIn('没有更多人', note)


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class BuyTests(unittest.TestCase):
    GOOD = rules.Good('永生花束', 10000) if np is not None else None

    def buy(self, orders, coins_after, received=True, count=2):
        """orders: 兑换窗口依次读到的内容。"""
        journal = Mock(begin=Mock(return_value='t'), assert_clear=Mock())
        run = gift.GiftRun(Mock(), Mock(), Mock(), SimpleNamespace(journal=journal, expired=lambda: False), rules.settings({}))
        run.frame, run.click, shown = Mock(), Mock(), iter(orders)
        clock = iter(range(10_000))
        latest = [None]

        def click(name, point):
            if name in ('good', 'more'):
                latest[0] = next(shown, latest[0])
        run.click.side_effect = click
        with patch.object(ui, 'order', lambda *_: latest[0]), patch.object(ui, 'received', lambda *_: received), \
                patch.object(ui, 'coins', lambda *_: coins_after), patch.object(gift, 'monotonic', lambda: next(clock)/10):
            try:
                return run.buy(self.GOOD, count, (1, 2), 50000), run, journal
            except RuntimeError as error:
                return error, run, journal

    def clicks(self, run):
        return [call.args[0] for call in run.click.call_args_list]

    def test_bought_only_when_the_balance_drops_by_the_total(self):
        orders = [ui.Order('永生花束', 1, 10000, (3, 4)), ui.Order('永生花束', 2, 20000, (3, 4))]
        left, run, journal = self.buy(orders, 30000)
        self.assertEqual((left, run.spent, run.bought, run.actions), (30000, 20000, {'永生花束': 2}, 1))
        self.assertEqual(self.clicks(run), ['good', 'more', 'buy', 'blank'])
        journal.confirm.assert_called_once()

    def test_wrong_window_never_reaches_confirm(self):
        first = ui.Order('永生花束', 1, 10000, (3, 4))
        for orders in ([ui.Order('魔术扑克', 1, 10000, (3, 4))], [ui.Order('永生花束', 1, 2000, (3, 4))],
                       [first, ui.Order('永生花束', 3, 30000, (3, 4))], [first, ui.Order('永生花束', 2, 25000, (3, 4))]):
            error, run, journal = self.buy(orders, 30000)
            self.assertIsInstance(error, RuntimeError)
            self.assertNotIn('buy', self.clicks(run))
            journal.begin.assert_not_called()

    def test_unclear_purchase_is_kept_and_never_repeated(self):
        order = [ui.Order('永生花束', 1, 10000, (3, 4))]
        for coins_after, received in ((50000, True), (39999, True), (40000, False)):
            error, run, journal = self.buy(order, coins_after, received, count=1)
            self.assertIsInstance(error, RuntimeError)
            self.assertEqual((self.clicks(run).count('buy'), run.spent), (1, 0))
            journal.mark_uncertain.assert_called_once()
            journal.confirm.assert_not_called()


class GiveGame:
    PAGE = (3, 12)

    def give(self, after, owned=(2, 5), want=3, taps=(), blind=False, late=False, pages=0, home=False, journal=None,
             account=UID, left=3, when=NOW):
        """owned: 每个格子有几件。taps: 每次点击让「已选」多几件，没写的都是一件；blind 时点过就看不清；
        late 时选完以后又多出一件。pages: 送出后先演一段、再弹出「已获得」，一共几次；home 时演完就回到大世界。"""
        journal = journal or Mock(begin=Mock(return_value='t'), assert_clear=Mock(),
                                  path=Path(self.enterContext(TemporaryDirectory()))/'daily-pending-gift.json')
        run = gift.GiftRun(Mock(), Mock(), Mock(), SimpleNamespace(journal=journal, expired=lambda: False),
                           rules.settings({}))
        cards = tuple(ui.Card((111 + 95*i, 892), True, True) for i in range(len(owned)))
        chosen, sent, clock, taps = dict.fromkeys(cards, 0), [], iter(range(10_000)), iter(taps)

        def click(name, point):
            nonlocal pages, scene
            if name == 'submit':
                sent.append(point)
            elif name == 'blank':
                pages, scene = pages-1, 300
            else:
                chosen[next(c for c in cards if c.point == point)] += next(taps, 1)

        def picked(frame, c):
            return None if blind and run.click.called else ui.Picked(chosen[c], chosen[c] >= owned[cards.index(c)])

        def read(*_):
            nonlocal late
            chosen[cards[0]], late = chosen[cards[0]] + late, False
            return [('清空选择', (1488, 988)), ('赠送', (1752, 988))]
        scene = 300  # 一段表演有多少帧，每帧 0.1 秒

        def received(*_):
            nonlocal scene
            scene -= bool(sent and pages)
            return bool(sent and pages and scene <= 0)
        run.frame, run.click = Mock(), Mock(side_effect=click)
        run.task.in_world = lambda frame, mode: bool(home and sent and not pages)
        before = ui.GiftPage(*self.PAGE, cards)
        selected = ui.GiftPage(left, before.today, cards)
        with patch.object(ui, 'picked', picked), patch.object(ui, 'read', read), \
                patch.object(ui, 'gift_page', lambda *_: selected if not sent else None if pages else after), \
                patch.object(gift, 'uid', lambda *_: account, create=True), \
                patch.object(gift, 'datetime', Mock(now=lambda *_: when)), \
                patch.object(ui, 'received', received), \
                patch.object(gift, 'monotonic', lambda: next(clock)/10):
            try:
                return run.give('甲', before, list(cards), want), run, journal, sent, list(chosen.values())
            except RuntimeError as error:
                return error, run, journal, sent, list(chosen.values())


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class GiveTests(GiveGame, unittest.TestCase):
    def test_pending_gift_keeps_both_counts_and_a_local_account_digest(self):
        marks = []
        for _ in range(2):
            with TemporaryDirectory() as folder:
                journal = ActionJournal(Path(folder)/'daily-pending.json').for_module('gift')
                _, _, _, sent, _ = self.give(None, want=2, journal=journal)
                self.assertEqual(len(sent), 1)
                raw = journal.path.read_text(encoding='utf8')
                effect = json.loads(raw)['expected_effect']
                self.assertNotIn(UID, effect)
                self.assertRegex(effect, r'^甲 剩余 3 → 1，今日可赠送 12 → 10，游戏日 2026-12-26，账号 [0-9a-f]{24}$')
                marks.append(effect)
        self.assertNotEqual(*marks)

    def test_no_submit_when_personal_count_changed(self):
        error, _, journal, sent, _ = self.give(None, left=2)
        self.assertIsInstance(error, RuntimeError)
        self.assertEqual(sent, [])
        journal.begin.assert_not_called()

    def test_unreadable_account_still_gives_but_the_record_says_so(self):
        _, run, journal, sent, _ = self.give(ui.GiftPage(0, 9, ()), account=None)
        self.assertEqual((run.given, len(sent)), ({'甲': 3}, 1))
        self.assertTrue(journal.begin.call_args[0][0].expected_effect.endswith('账号 未读到'))

    def test_all_gifts_go_in_one_submit(self):
        after, run, journal, sent, chosen = self.give(ui.GiftPage(0, 9, ()))
        self.assertEqual((after.today, run.given, run.actions, sent, chosen), (9, {'甲': 3}, 1, [(1752, 988)], [2, 1]))
        journal.confirm.assert_called_once()

    def test_gives_what_there_is(self):
        _, run, _, _, chosen = self.give(ui.GiftPage(2, 11, ()), owned=(1,))
        self.assertEqual((run.given, chosen), ({'甲': 1}, [1]))

    def test_a_lost_click_is_repeated(self):
        after, run, _, sent, chosen = self.give(ui.GiftPage(0, 9, ()), taps=(0, 1, 0))
        self.assertEqual((run.given, len(sent), chosen, run.click.call_count), ({'甲': 3}, 1, [2, 1], 6))

    def test_the_count_on_screen_decides_not_the_clicks(self):
        after, run, _, sent, chosen = self.give(ui.GiftPage(0, 9, ()), owned=(3,), taps=(2, 1))
        self.assertEqual((run.given, len(sent), chosen, run.click.call_count), ({'甲': 3}, 1, [3], 3))

    def test_nothing_is_sent_when_the_selection_is_not_as_wanted(self):
        for message, clicks, given in (('没能选中礼物', 2, {'taps': (0, 0)}),
                                       ('看不清选了几件礼物，没有送出', 1, {'blind': True}),   # 不盲点第二下
                                       ('礼物选多了，没有送出', 1, {'taps': (4,)}),
                                       ('选中礼物后没能核对件数和次数，没有送出', 3, {'late': True})):
            error, run, journal, sent, _ = self.give(None, owned=(5,), **given)
            self.assertEqual((str(error), run.click.call_count, sent, run.given), (message, clicks, [], {}))
            journal.begin.assert_not_called()

    def clicks(self, run, name):
        return [call.args[0] for call in run.click.call_args_list].count(name)

    def test_friendship_pages_are_closed_before_the_count_is_checked(self):
        for pages in (1, 3):  # 每次都先演 30 秒，三次一共比 40 秒长
            after, run, journal, sent, _ = self.give(ui.GiftPage(0, 9, ()), pages=pages)
            self.assertEqual((after.today, run.given, len(sent), self.clicks(run, 'blank')), (9, {'甲': 3}, 1, pages))
            journal.confirm.assert_called_once()

    def test_back_in_the_world_without_a_receipt_stays_pending(self):
        """用真的待核记录：看到新的次数才销账，只回到大世界时留着，不算送出，也不再点「赠送」。"""
        for pages in (0, 1):
            for home, after, given in ((False, ui.GiftPage(0, 9, ()), {'甲': 3}), (True, None, {})):
                with self.subTest(pages=pages, home=home), TemporaryDirectory() as folder:
                    journal = ActionJournal(Path(folder)/'daily-pending.json', Path(folder)/'estate-pending.txt')
                    ended, run, _, sent, _ = self.give(after, pages=pages, home=home, journal=journal)
                    self.assertEqual((run.given, len(sent), journal.has_pending()), (given, 1, home))
                    self.assertEqual(str(ended) == '点了「赠送」后回到大世界，没看到剩余次数', home)

    def test_an_extra_chance_does_not_hide_gifts_that_arrived(self):
        """12-26 实录：3 件都送到了，画面从「3/3 (+0)」、12 变成「1/3 (+1)」、9。用真的 gift_page 和待核记录。"""
        for row, today, arrived in (('1/3(+1)', 9, True), ('0/3(+0)', 9, True),
                                    ('3/3(+0)', 12, False), ('1/3(+1)', 12, False),  # 今日次数没变
                                    ('1/3(+1)', 10, False), ('1/3(+1)', 8, False),   # 今日次数少得不对
                                    ('1/3(+0)', 9, False), ('0/3(+1)', 9, False), ('2/3(+1)', 9, False),
                                    ('1/3(+D)', 9, False)):                          # 括号读不清
            with self.subTest(row=row, today=today), TemporaryDirectory() as folder:
                journal = ActionJournal(Path(folder)/'daily-pending.json', Path(folder)/'estate-pending.txt')
                _, run, _, sent, _ = self.give(shown(row, today), journal=journal)
                self.assertEqual((run.given, len(sent), journal.has_pending()), ({'甲': 3} if arrived else {}, 1, not arrived))

    def test_a_page_that_never_closes_ends_unclear(self):
        error, run, journal, sent, _ = self.give(ui.GiftPage(0, 9, ()), pages=99)
        self.assertEqual((str(error), len(sent), self.clicks(run, 'blank')), ('「已获得」没有关闭', 1, 6))
        journal.mark_uncertain.assert_called_once()

    def test_unclear_result_is_kept_and_never_sent_again(self):
        for after in (None, ui.GiftPage(3, 9, ()), ui.GiftPage(1, 10, ()), ui.GiftPage(2, 11, ())):
            error, run, journal, sent, _ = self.give(after)
            self.assertIsInstance(error, RuntimeError)
            self.assertEqual((len(sent), run.given), (1, {}))
            journal.mark_uncertain.assert_called_once()
            journal.confirm.assert_not_called()


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class GiftModuleTests(unittest.TestCase):
    def run_module(self, pending=False, effect=None, given=None, refused=None, **config):
        window = SimpleNamespace(visible_monitors=[])
        native = SimpleNamespace(hwnd_window=window)
        window.visible_monitors.append(native)
        task = SimpleNamespace(config=config, executor=SimpleNamespace(
            interaction=SimpleNamespace(foreground_input=lambda: native)))
        gateway = SimpleNamespace(journal=Mock(has_pending=lambda: pending, assert_clear=Mock()))
        with patch.object(gift, 'GiftRun') as cls:
            cls.return_value.given, cls.return_value.bought, cls.return_value.actions = given or {}, {}, len(given or {})
            cls.return_value.refused, cls.return_value.summary.return_value = refused or {}, '已送'
            cls.return_value.run.side_effect = effect or ['说明']
            result = gift.GiftModule().run(task, Mock(assert_valid=Mock()), gateway)
        return result, window, cls

    def test_result_states(self):
        result, window, _ = self.run_module(given={'甲': 3, '乙': 1})
        self.assertEqual((result.status, result.verified_actions, result.returned_home), (ModuleStatus.COMPLETED, 2, True))
        self.assertEqual(window.visible_monitors, [])
        self.assertEqual(self.run_module()[0].status, ModuleStatus.SKIPPED_NO_WORK)
        self.assertEqual(self.run_module(effect=RuntimeError('停'))[0].status, ModuleStatus.FAILED)
        self.assertEqual(self.run_module(effect=RuntimeError('停'))[0].note, '停')
        for done in ({'given': {'甲': 1}}, {'refused': {'甲': '甲被任务占用'}}):
            self.assertEqual(self.run_module(effect=RuntimeError('停'), **done)[0].note, '停；已送')
        why = '点了「赠送」后回到大世界，没看到剩余次数'
        result = self.run_module(effect=RuntimeError(why), given={'甲': 1}, pending=True)[0]
        self.assertEqual((result.status, result.note),
                         (ModuleStatus.UNCERTAIN, f'购买或送礼结果不明，已保留待核记录；{why}；已送'))
        self.assertEqual(note_cause(result.note).reason, why)

    def test_leave_waits_for_menu_then_world_without_reading_companions(self):
        task = Mock()
        run = gift.GiftRun(task, Mock(), Mock(), Mock(), rules.settings({}))
        run.frame = Mock(side_effect=[None, MENU, MENU, gift.HOME, gift.HOME])
        task.main_page.side_effect = lambda frame, mode: frame
        with patch.object(ui, 'companion') as companion:
            run.leave()
            companion.assert_not_called()
        self.assertEqual(run.native.send_reward_esc.call_count, 2)

    def test_a_stopped_round_goes_back_page_by_page(self):
        for places, back, pressed in (([gift.HOME], True, 0), ([None, 'companions', MENU, gift.HOME], True, 3),
                                      ([None]*9, False, 8), ([None, RuntimeError('按住 F10')], False, 1)):
            run = gift.GiftRun(Mock(), Mock(), Mock(), Mock(), rules.settings({}))
            run.wait, run.back = Mock(side_effect=places), Mock()
            self.assertEqual((run.retreat(), run.back.call_count), (back, pressed))

    def test_bad_settings_send_nothing(self):
        for config in ({rules.PEOPLE: 0}, {rules.EACH: True}, {rules.ORDER: ''}):
            result, _, cls = self.run_module(**config)
            self.assertEqual(result.status, ModuleStatus.NOT_AUTHORIZED)
            cls.assert_not_called()


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class PendingGiftTests(GiveGame, Fixture):
    hint = '上次送礼没核实，点左边「待核验」处理后再跑'

    def setUp(self):
        super().setUp()
        self.path = self.journal.for_module('gift').path
        salt = self.write('gift.salt', bytes(range(16)))
        self.account = blake2b(UID.encode(), salt=salt, digest_size=12).hexdigest()
        self.now = NOW
        clock = self.enterContext(patch.object(gift, 'datetime', wraps=datetime, create=True))
        clock.now.side_effect = lambda *_: self.now
        self.native = Mock(size=(1920, 1080), target=1, hwnd_window=SimpleNamespace(hwnd=1, visible_monitors=[]))
        executor = SimpleNamespace(method=SimpleNamespace(hwnd_window=self.native.hwnd_window), check_enabled=Mock(),
                                   interaction=SimpleNamespace(foreground_input=lambda: self.native),
                                   next_frame=lambda **_: np.zeros((1080, 1920, 3), np.uint8))
        self.task = SimpleNamespace(config={'自动执行授权': True, rules.ENABLED: True}, executor=executor,
                                    check_exit_policy=Mock(), sleep=Mock())
        self.reads, self.started = [], []

    def interrupted(self):
        """上一轮点过赠送，没等到回执。沿用它实际写下的记录。"""
        with patch('src.daily_flow.journal._now', return_value=self.now.isoformat()):
            _, _, _, sent, _ = self.give(None, journal=self.journal.for_module('gift'), when=self.now)
        self.assertEqual(len(sent), 1)
        return self.path.read_bytes()

    def pending(self, effect=None, when=None, day='2026-12-26', **changes):
        if effect is None:
            effect = f'甲 剩余 3 → 0，今日可赠送 12 → 9，游戏日 {day}，账号 {self.account}'
        entry = daily_record(module_id='gift', action_id='gift_give', token='gift:gift_give:123',
                             expected_page='gift', target_key='gift_submit', expected_effect=effect,
                             created_at=(when or self.now).isoformat(), uncertain='送礼未核验')
        return self.write(self.path.name, {**entry, **changes})

    def play(self, *counts, left=0, account=UID, person='甲', after_read=None, following=()):
        self.reads.clear()
        self.visited = []

        def pick(run, accept, target):
            self.assertEqual(target, '甲')
            return person if accept(person) else None

        def visit(run, name):
            self.assertTrue(self.path.exists())
            self.visited.append(name)
            return ui.GiftPage(left, counts[0], ())

        def read(frame, task):
            self.reads.append(self.path.exists())
            self.last_frame = frame
            if after_read:
                after_read()
            count = counts[len(self.reads)-1]
            return ui.GiftPage(left, count, ()) if count is not None else None

        def read_uid(frame, task):
            self.assertIs(frame, self.last_frame)
            return account[len(self.reads)-1] if isinstance(account, tuple) else account

        def start(run):
            self.started.append((len(self.reads), self.path.exists()))
            run.lease.assert_valid()
            return '说明'

        with patch.object(ui, 'gift_page', read), patch.object(gift, 'uid', read_uid, create=True), \
                patch.multiple(gift.GiftRun, run=start, pick=pick, visit=visit, open_companions=lambda _: None):
            return DailyOrchestrator(self.task, [gift.GiftModule(), *following], ActionGateway(self.task, self.journal),
                                     lease_manager=self.leases, propagate_exceptions=(AssertionError, IndexError)).run()

    def settled(self, raw, evidence):
        self.assertFalse(self.path.exists())
        folder = self.dir / ARCHIVE_DIR_NAME
        result, = folder.glob('*.result.json')
        detail = json.loads(result.read_bytes())
        self.assertEqual((folder / detail['archived_file']).read_bytes(), raw)
        self.assertIn(evidence, detail['basis'])
        self.assertNotIn('人工', detail['note'])

    def locked(self, report, raw):
        self.assertTrue(report.pending)
        self.assertEqual(self.path.read_bytes(), raw)
        self.assertEqual(self.started, [])
        self.native.send_reward_esc.assert_not_called()
        self.native.click_client.assert_not_called()
        view = report.to_observation()
        self.assertEqual(view.record, self.path.name)
        self.assertEqual(view.headline, self.hint)
        self.assertIsNotNone(note_cause(self.hint))
        lines = [translate('DailyUnifiedTask', f'info_set {key} {value}') for key, value in result_rows(report)]
        self.assertTrue(any(line and self.hint in line[1] for line in lines), lines)

    def test_delivered_before_buying_or_giving(self):
        raw = self.interrupted()
        report = self.play(9, 9)
        self.assertEqual(self.visited, ['甲'])
        self.assertEqual(self.started, [(2, False)])
        self.assertEqual(self.reads, [True, True])
        self.assertFalse(report.pending)
        self.assertEqual((report.action_count, report.verified_count), (0, 0))
        self.settled(raw, '今日可赠送 9，已送出')

    def test_missing_when_checking_a_previous_gift_keeps_the_record(self):
        raw = self.pending()
        clock, opened = iter(range(1000)), Mock()
        self.task.in_world, self.task.info_set = lambda *_: True, Mock()
        with patch.object(gift, 'monotonic', lambda: next(clock)/10), \
                patch.multiple(ui, prompt=lambda *_: (1130, 644), find=lambda *_: None, read=lambda *_: []), \
                patch.multiple(gift.GiftRun, pick=lambda *_: '甲', frame=lambda _: object(), click=Mock(),
                               open_companions=opened, run=Mock()):
            report = DailyOrchestrator(self.task, [gift.GiftModule()], ActionGateway(self.task, self.journal),
                                       lease_manager=self.leases).run()
            gift.GiftRun.run.assert_not_called()
        self.locked(report, raw)
        self.assertEqual(opened.call_count, 2)
        self.assertIn('传送后没看到甲，可能在做任务', report.notes)
        self.assertNotIn(('f',), [call.args[0] for call in self.native.activity_keys.call_args_list])

    def test_unchanged_across_midnight_is_still_the_same_day(self):
        self.now = self.now.replace(hour=2)
        raw = self.pending(when=self.now.replace(day=25, hour=23), day='2026-12-25')
        self.assertFalse(self.play(12, 12, left=3).pending)
        self.assertEqual(self.started, [(2, False)])
        self.settled(raw, '今日可赠送 12，未送出')

    def test_gifts_given_by_hand_to_another_person_do_not_match(self):
        raw = self.interrupted()
        self.locked(self.play(9, 9, left=3), raw)
        self.locked(self.play(12, 12, left=0), raw)
        self.locked(self.play(9, 9, person='乙'), raw)
        self.assertEqual(self.visited, [])

    def test_account_changed_or_missing_even_when_both_counts_match(self):
        raw = self.interrupted()
        for account in ('100200301', None, (UID, '100200301'), ('100200301', UID)):
            self.locked(self.play(9, 9, account=account), raw)
            self.locked(self.play(12, 12, left=3, account=account), raw)
        self.write('gift.salt', b'')
        self.locked(self.play(9, 9), raw)
        (self.dir/'gift.salt').unlink()
        self.locked(self.play(9, 9), raw)
        self.assertFalse((self.dir/'gift.salt').exists())

    def test_old_record_cannot_prove_either_result(self):
        raw = self.pending('今日可赠送 12 → 9')
        self.locked(self.play(9, 9), raw)
        self.locked(self.play(12, 12, left=3), raw)
        self.assertEqual(self.visited, [])

    def test_invalid_or_unclear_day_keeps_the_lock(self):
        for start, end, day in ((3, 4, '2026-12-25'), (4, 5, '2026-12-25'),
                                (3, 8, '2026-12-26'), (6, 8, '2026-12-25')):
            self.now = NOW.replace(hour=end)
            raw = self.pending(when=NOW.replace(hour=start), day=day)
            self.locked(self.play(9, 9), raw)
            self.assertEqual(self.visited, [])

    def test_next_day_keeps_the_unknown_result_and_uses_todays_plan(self):
        raw = self.interrupted()
        self.now += timedelta(days=1)
        self.task.config.update({rules.ONLY: ['乙'], rules.EACH: 2, rules.BUY: False, rules.ANY: True})
        full = ui.GiftPage(3, 12, ())
        today = ui.GiftPage(2, 10, (card(),))
        visits, gifts = [], []

        def visit(run, name):
            visits.append((name, self.path.exists()))
            return full if name == '甲' else today

        def give(run, name, page, cards, want):
            gifts.append((name, want, run.plan.buy))
            run.given[name] = want
            return ui.GiftPage(1, 9, ())

        with patch.object(gift, 'uid', lambda *_: UID), patch.object(ui, 'gift_page', lambda *_: full), \
                patch.multiple(gift.GiftRun, open_companions=lambda _: None, leave=lambda _: None,
                               pick=lambda run, accept, target: target, wait=lambda *_: (1, 300), visit=visit, give=give):
            report = DailyOrchestrator(self.task, [gift.GiftModule()], ActionGateway(self.task, self.journal),
                                       lease_manager=self.leases).run()
        self.assertEqual(visits, [('甲', True), ('乙', False)])
        self.assertEqual(gifts, [('乙', 1, False)])
        self.assertFalse(report.pending)
        self.assertEqual(report.modules[0].note, '已送乙 1 件')
        self.settled(raw, '今日可赠送 12')
        result, = (self.dir / ARCHIVE_DIR_NAME).glob('*.result.json')
        detail = json.loads(result.read_bytes())
        self.assertEqual(detail['status'], '已归档，结果未核对')
        self.assertNotIn('已送出', detail['basis'])
        self.assertNotIn('未送出', detail['basis'])
        self.assertIn('新的一天，未核对，未补送', detail['note'])
        self.assertEqual(report.saved_dict()['notes'], [detail['note']])
        self.assertIn(detail['note'], report.to_observation().note)

    def test_next_day_needs_both_full_counts_on_both_frames(self):
        raw = self.pending(when=NOW.replace(hour=3), day='2026-12-25')
        for counts, left in (((9, 9), 0), ((11, 11), 3), ((12, 12), 2), ((12, 11), 3), ((None, 12), 3)):
            with self.subTest(counts=counts, left=left):
                report = self.play(*counts, left=left)
                self.locked(report, raw)
                self.assertEqual(self.reads, [True, True])
                self.assertIn('今日可赠送', report.to_observation().note)
        self.assertFalse(self.archived())

    def test_fast_clock_cannot_settle_a_gift_that_arrived_today(self):
        raw = self.interrupted()
        self.now += timedelta(days=1)
        self.locked(self.play(9, 9), raw)
        self.assertEqual(self.reads, [True, True])

    def test_next_day_still_needs_the_same_account_and_person(self):
        raw = self.interrupted()
        self.now += timedelta(days=1)
        for account in ('100200301', None, (UID, None), ('100200301', UID)):
            self.locked(self.play(12, 12, left=3, account=account), raw)
            self.assertEqual(self.reads, [True, True])
        self.locked(self.play(12, 12, left=3, person='乙'), raw)
        self.assertFalse(self.visited)

    def test_next_day_cannot_be_unclear_or_change_between_frames(self):
        raw = self.interrupted()
        self.now = NOW.replace(day=28, hour=4, minute=30)
        self.locked(self.play(12, 12, left=3), raw)
        self.assertFalse(self.visited)
        self.now = self.now.replace(hour=3, minute=59, second=59)
        self.task.sleep.side_effect = lambda _: setattr(self, 'now', self.now.replace(hour=5, minute=0))
        self.locked(self.play(12, 12, left=3), raw)
        self.assertEqual(self.reads, [True, True])

    def test_next_day_does_not_release_old_format_or_purchases(self):
        self.now += timedelta(days=1)
        raw = self.pending('今日可赠送 12 → 9', NOW)
        self.locked(self.play(12, 12, left=3), raw)
        self.assertFalse(self.visited)
        raw = self.pending(when=NOW, token='gift:gift_buy:1', action_id='gift_buy',
                           expected_page='gift_shop', target_key='gift_shop_confirm')
        report = self.play(12, 12, left=3)
        self.locked(report, raw)
        self.assertIn('古董币', report.to_observation().note)
        self.assertFalse(self.visited)

    def test_two_pending_records_including_a_purchase_stay_locked(self):
        raw = self.interrupted()
        self.now += timedelta(days=1)
        for operation in ({'token': 'gift:gift_give:2'},
                          dict(token='gift:gift_buy:2', action_id='gift_buy', expected_page='gift_shop',
                               target_key='gift_shop_confirm')):
            self.write(self.journal.path.name, {**json.loads(raw), **operation})
            before = self.tree()
            self.assertTrue(self.play(12, 12, left=3).pending)
            self.assertEqual(self.tree(), before)
            self.assertEqual((self.started, self.visited), ([], []))

    def test_next_day_never_overwrites_an_earlier_gift(self):
        first = self.interrupted()
        self.now += timedelta(days=1)
        with patch('src.daily_flow.journal._new_stamp', return_value='same'):
            self.assertFalse(self.play(12, 12, left=3).pending)
        self.settled(first, '今日可赠送 12')
        history = self.tree()
        second = self.pending(f'甲 剩余 2 → 1，今日可赠送 8 → 7，游戏日 2026-12-27，账号 {self.account}')
        self.now += timedelta(days=1)
        with patch('src.daily_flow.journal._new_stamp', side_effect=['same', 'next', 'guard']):
            self.assertFalse(self.play(12, 12, left=3).pending)
        self.assertEqual(self.started, [(2, False), (2, False)])
        self.assertEqual((self.dir / ARCHIVE_DIR_NAME / 'daily-pending-gift-next.json').read_bytes(), second)
        for path, data in history.items():
            self.assertEqual((self.dir / path).read_bytes(), data)

    def test_crash_after_moving_an_old_gift_does_not_repeat_it(self):
        raw = self.interrupted()
        self.now += timedelta(days=1)

        def crash(step):
            if step == 'moved':
                raise Kill()
        with patch('src.daily_flow.journal._crash_point', crash), self.assertRaises(Kill):
            self.play(12, 12, left=3)
        self.assertFalse(self.leases.held)
        self.assertFalse(self.started)
        self.settled(raw, '今日可赠送 12')
        self.journal = ActionJournal(self.journal.path, self.journal.legacy_path)
        self.task.config['自动执行授权'] = False
        self.assertEqual(self.play().overall_status, 'not_authorized')
        self.assertFalse(self.started)
        self.task.config['自动执行授权'] = True
        self.assertFalse(self.play().pending)
        self.assertEqual(self.started, [(0, False)])
        self.settled(raw, '今日可赠送 12')

    def test_reset_during_read_does_not_claim_nothing_was_spent(self):
        self.now = self.now.replace(hour=3, minute=59, second=59)
        raw = self.interrupted()

        def reset():
            self.now = self.now.replace(hour=5, minute=0, second=0)
        self.locked(self.play(12, 12, left=3, after_read=reset), raw)
        self.assertTrue(self.reads)

    def test_gift_near_reset_is_marked_for_manual_review(self):
        self.now = self.now.replace(hour=4, minute=59)
        raw = self.interrupted()
        self.assertIn('游戏日 未确认', json.loads(raw)['expected_effect'])
        self.now = NOW
        self.locked(self.play(9, 9), raw)
        self.assertEqual(self.visited, [])

    def test_zero_is_readable_and_other_tasks_stay_locked(self):
        mail = FakeModule('mail', '邮件')
        other = self.write('daily-pending-mail.json', daily_record(expected_page='reward_mail'))
        raw = self.pending(f'甲 剩余 2 → 0，今日可赠送 2 → 0，游戏日 2026-12-26，账号 {self.account}', uncertain='')
        report = self.play(0, 0, following=[mail])
        self.assertEqual((mail.calls, self.started), (0, [(2, False)]))
        self.assertEqual((self.dir / 'daily-pending-mail.json').read_bytes(), other)
        self.assertEqual(set(report.locks), {'daily-pending-mail.json'})
        self.settled(raw, '今日可赠送 0，已送出')

    def test_two_fresh_equal_readings_are_required(self):
        for counts in ((10, 10), (9, 12), (None, 9), (9, None), (None, None)):
            with self.subTest(counts=counts):
                raw = self.pending()
                self.locked(self.play(*counts), raw)
                self.assertEqual(len(self.reads), 2)
        frame = self.task.executor.next_frame()
        self.task.executor.next_frame = lambda **_: frame
        self.locked(self.play(9, 9), raw)
        self.assertEqual(len(self.reads), 1)

    def test_wrong_record_is_never_settled_even_after_reset(self):
        old = self.now.replace(day=25)
        for left, today in (('3 → 1', '12 → 9'), ('4 → 1', '12 → 9'), ('3 → 0', '13 → 10'), ('3 → 3', '9 → 9')):
            raw = self.pending(f'甲 剩余 {left}，今日可赠送 {today}，游戏日 2026-12-26，账号 {self.account}')
            self.locked(self.play(), raw)
        for effect in ('今日可赠送 12 → 9？', '今日可赠送 12 → 8', '今日可赠送 13 → 10', '今日可赠送 9 → 12'):
            with self.subTest(effect=effect):
                raw = self.pending(effect, old)
                self.locked(self.play(), raw)
        raw = self.pending(when=old, token='gift:gift_buy:1', action_id='gift_buy', expected_page='gift_shop',
                           target_key='gift_shop_confirm')
        self.locked(self.play(), raw)
        raw = self.pending(when=self.now.replace(day=27))
        self.locked(self.play(), raw)
        raw = self.write(self.path.name, b'{')
        self.locked(self.play(), raw)
        self.assertEqual(self.reads, [])

    def test_replacement_during_read_is_not_archived(self):
        self.pending()
        other = []
        next_item = FakeModule('roam', '足迹', order=40)
        report = self.play(9, 9, after_read=lambda: other.append(self.pending(token='gift:gift_give:456')),
                           following=[next_item])
        self.assertTrue(other)
        self.assertEqual(self.tree(), {self.path.name: other[-1], 'gift.salt': bytes(range(16))})
        self.assertTrue(report.pending)
        self.assertEqual((self.started, next_item.calls), ([], 0))
        self.assertIsNone(report.to_observation().record)  # 不能把换来的文件指认为刚才核对的那笔

    def test_cannot_archive_keeps_the_lock(self):
        raw = self.pending()
        with patch('src.daily_flow.journal._write_new_bytes', side_effect=OSError):
            self.locked(self.play(9, 9), raw)

    def test_from_gift_page_reopens_companions_before_selecting(self):
        raw = self.pending()
        route = ['送礼']*2 + [gift.HOME]*2 + [MENU]*2 + ['同谋']*2
        places = iter(route*2 + ['同谋']*2 + [gift.HOME]*2)
        self.task.main_page = lambda f, mode: f if f in (gift.HOME, MENU) else None
        self.task.in_menu = lambda f, mode: f == MENU
        page = shown('1/3(+1)', 9)
        with patch.object(gift, 'uid', lambda *_: UID, create=True), \
                patch.multiple(ui, companion=lambda f, _: f == '同谋', find=lambda *_: (1, 2),
                               gift_page=lambda *_: page, progress=lambda *_: (1, 300)), \
                patch.multiple(gift.GiftRun, frame=lambda _: next(places), pick=lambda *_: '甲',
                               visit=lambda *_: page, serve=Mock()):
            report = DailyOrchestrator(self.task, [gift.GiftModule()], ActionGateway(self.task, self.journal),
                                       lease_manager=self.leases).run()
            gift.GiftRun.serve.assert_not_called()
        self.assertIn('甲今天已送过', report.modules[0].note)
        self.assertEqual(self.native.send_reward_esc.call_count, 5)
        self.assertEqual(self.native.click_client.call_args.args[:2], ('gift_companions', (1, 2)))
        self.settled(raw, '今日可赠送 9，已送出')

    def test_crash_before_moving_original(self):
        raw = self.pending()

        def crash(step):
            if step == 'result_written':
                raise Kill()
        with patch('src.daily_flow.journal._crash_point', crash), self.assertRaises(Kill):
            self.play(9, 9)
        self.assertEqual(self.path.read_bytes(), raw)
        self.assertTrue(self.journal.for_module('gift').has_pending())
        self.assertFalse(self.leases.held)
        self.assertFalse(self.started)


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class DailyRoundTests(unittest.TestCase):
    """真的任务设置、模块列表和总调度，只替换送礼与足迹各自的操作。"""

    def play(self, stop=None, home=True, **config):
        task, _ = load_task()
        native = SimpleNamespace(hwnd_window=SimpleNamespace(visible_monitors=[]))
        task.executor.interaction = SimpleNamespace(foreground_input=Mock(return_value=native))
        task.config.update({'自动执行授权': True, '城市地产': False, '邮件': False, '声望奖励': False,
                            '成就奖励': False, '侦探行令': False, **config})
        order = []

        def roam(*_, **__):
            order.append('roam')
            return ModuleResult('roam', ModuleStatus.COMPLETED, returned_home=True)

        def give():
            order.append('gift')
            if stop:
                raise RuntimeError(stop)
            return '说明'
        with patch.object(gift, 'GiftRun') as cls, patch.object(RoamModule, 'run', roam):
            cls.return_value.configure_mock(given={}, bought={}, refused={}, actions=0)
            cls.return_value.run.side_effect, cls.return_value.retreat.return_value = give, home
            DailyOrchestrator(task, task.build_modules(), ActionGateway(task, NoPendingJournal())).run()
        return order, cls, task.executor.interaction.foreground_input

    def test_switched_off_by_default_nothing_is_opened_or_bought(self):
        for config in ({}, {rules.ENABLED: False}):
            order, cls, native = self.play(**config)
            self.assertEqual(order, ['roam'])
            cls.assert_not_called()
            native.assert_not_called()

    def test_switched_on_it_runs_before_the_footprints(self):
        self.assertEqual(self.play(**{rules.ENABLED: True})[0], ['gift', 'roam'])

    def test_nothing_is_pressed_after_a_stop_signal_even_once_the_key_is_up(self):
        """停手信号只响一下：之后窗口、按键和 F10 都正常，不拦住的话会一路按 Esc 退回去。"""
        from src.daily_flow.window_retry import INTERRUPTIONS, UNCLEAR_INPUT, blocked, hard_stop
        self.addCleanup(INTERRUPTIONS.clear)
        cases = [(lambda: RuntimeError('没有打开角色列表'), 8, ['gift']),    # 对照：普通失败会退回，按满 8 次仍没回到大世界
                 (lambda: hard_stop('光标偏移，停止点击。'), 0, ['gift']),
                 (lambda: hard_stop('按下 F10，停止本次前台操作'), 0, ['gift']),
                 (lambda: hard_stop(UNCLEAR_INPUT), 0, ['gift']),
                 (lambda: blocked('窗口被遮挡'), 0, ['gift', 'gift', 'roam'])]     # 遮挡恢复后由总调度从这一项继续
        for signal, pressed, expected in cases:
            with self.subTest(str(signal())):
                order, native = self.interrupted(signal)
                self.assertEqual(order, expected)
                self.assertEqual(native.send_reward_esc.call_count, pressed)

    def interrupted(self, signal):
        """第一次送礼时收到 signal，之后一切正常。退回用的是真的 GiftRun。"""
        task, _ = load_task()
        native = Mock(hwnd_window=SimpleNamespace(visible_monitors=[]))
        task.executor.interaction = SimpleNamespace(foreground_input=lambda: native)
        task.wait_window_ready = lambda *_: True
        task.config.update({'自动执行授权': True, '城市地产': False, '邮件': False, '声望奖励': False,
                            '成就奖励': False, '侦探行令': False, rules.ENABLED: True})
        order, signals = [], [signal]

        def give(_run):
            order.append('gift')
            if signals:
                raise signals.pop()()
            return '说明'

        def roam(*_, **__):
            order.append('roam')
            return ModuleResult('roam', ModuleStatus.COMPLETED, returned_home=True)
        with patch.object(gift.GiftRun, 'run', give), patch.object(gift.GiftRun, 'wait', lambda *_: None), \
                patch.object(RoamModule, 'run', roam):
            DailyOrchestrator(task, task.build_modules(), ActionGateway(task, NoPendingJournal())).run()
        return order, native

    def test_a_failed_gift_does_not_cost_the_footprints(self):
        self.assertEqual(self.play('没有打开角色列表', **{rules.ENABLED: True})[0], ['gift', 'roam'])
        self.assertEqual(self.play('没有打开角色列表', home=False, **{rules.ENABLED: True})[0], ['gift'])


if __name__ == '__main__':
    unittest.main()
