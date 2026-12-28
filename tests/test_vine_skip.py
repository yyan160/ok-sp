"""底栏动作识别的关键状态测试；真实录像回放单独核对。

Page 是合成结算页：按钮画真实样式的像素，文字按坐标交给 OCR 替身，读数框切到的字会缺失或读错。
道具位置均为假设，没有授权的多件道具画面。
"""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from src.daily_flow.modules import vine_skip


def draw_button(frame, x, light):
    frame[959:1019,x:x+319] = 210 if light else 30
    frame[959:964,x:x+319] = (170,190,210)
    frame[1014:1019,x:x+319] = (170,190,210)
    frame[959:1019,x:x+5] = (170,190,210)
    frame[959:1019,x+314:x+319] = (170,190,210)


class Page:
    """合成结算页。words 为 (文字, 中心 x, 中心 y[, 字高])。默认是跳过领奖后的免费退出页。"""

    def __init__(self, *words, title='竞秘成功', heading='获得道具', left='退出', right='重新挑战', light=False):
        self.base = np.zeros((1080, 1920, 3), np.uint8)
        draw_button(self.base, 547, False)
        draw_button(self.base, 1055, light)
        self.words = [w if len(w) == 4 else (*w, 26) for w in words]
        self.words += [(t, x, y, 30) for t, x, y in ((title, 964, 200), (heading, 961, 413),
                                                    (left, 702, 989), (right, 1216, 989)) if t]

    def boxes(self, x, y, r, b):
        """区域内的 (文字, 整页坐标)。字被左右切断读成 ')'，上下切掉三成以上整段读成 '7'，切掉七成读不到。"""
        found = []
        for text, cx, cy, size in self.words:
            widths = [size*(.6 if c.isascii() else 1) for c in text]
            left, top, bottom = cx-sum(widths)/2, cy-size/2, cy+size/2
            shown = (min(bottom, b)-max(top, y))/size
            if shown < .3:
                continue
            out, edges = '', []
            for c, w in zip(text, widths):
                part = (min(left+w, r)-max(left, x))/w
                if part >= .3:
                    out += (c if part >= .9 else ')') if shown >= .7 else '7' if c == text[0] else 'O'
                    edges += [max(left, x), min(left+w, r)]
                left += w
            if out:
                found.append((out, (min(edges), max(top, y), max(edges), min(bottom, b))))
        return sorted(found, key=lambda f: (round(f[1][1]/20), f[1][0]))

    def read(self, frame, task, *box):
        assert frame is self.base
        return tuple(t for t, _ in self.boxes(*box))

    def ocr(self, frame=None, x=0, y=0, to_x=1, to_y=1, **kwargs):
        """区域 OCR 的替身：按相对区域读取，返回整页坐标。"""
        box = round(x*1920), round(y*1080), round(to_x*1920), round(to_y*1080)
        return [SimpleNamespace(name=t, x=l, y=u, width=r-l, height=d-u) for t, (l, u, r, d) in self.boxes(*box)]

    def action(self, why=None, **task):
        with patch.object(vine_skip, '_read', new=self.read):
            args = {} if why is None else {'why': why}
            return vine_skip.result_action(self.base, SimpleNamespace(ocr=self.ocr, **task), **args)


SHARE = ('2/15', 962, 601)
SENTENCE = ('有竞秘奖励需要耗费空闲行程领取,可能获得', 962, 646, 20)
COST = ('消耗:10', 1217, 932)
PAID = dict(left='跳过', right='领取奖励', light=True)


def row(*texts, gap=150, center=960, y=600):
    """一排居中的首通数量，间距是假设值。"""
    return [(t, center+gap*(i-(len(texts)-1)/2), y) for i, t in enumerate(texts)]


# 改动前已能退出的布局，防止退步。
WORKED = {
    '无首通': [],
    '单件居中': row('30'),
    '单件大数量': row('30000'),
    '单件数量分两段': [('30', 940, 600), ('000', 980, 600)],
    '两件，数量都在中央框外': row('30', '30000', gap=240),
    '三件，只有中间在框内': row('5', '30', '1000', gap=170),
    '数量带千分位或万': row('1,000', '1.5万', gap=300),
    '回合总数在右上角': [*row('30'), ('回合9/9', 1684, 85)],
}
# 改动前被中央数量框或说明框拒绝的布局（#148）。
REJECTED = {
    '数量带加乘号': row('×2', 'x30', '+3', gap=300),
    '单件右移，数字被框边切断': [('30', 1020, 600)],
    '两件并排，都被框边切断': row('30', '15', gap=132),
    '两件并排，含被切断的大数量': row('30000', '5', gap=150),
    '四件': row('1', '20', '300', '4000', gap=140),
    '两排': [*row('30', '5', gap=240, y=560), *row('2', '10', gap=120, y=700), *row('8', y=645)],
    '数量偏上，被上沿切断': row('30', y=577),
    '数量偏下，落在说明区': row('30', '15', gap=200, y=645),
    '数量在两框交界': row('30', y=628),
}
LAYOUTS = {**WORKED, **REJECTED}


class MultiItemExitTest(unittest.TestCase):
    """#148 首通道具件数和位置不影响退出判断，付费迹象在任何位置都不点。"""

    def test_exit_does_not_depend_on_item_count_or_position(self):
        for name, words in LAYOUTS.items():
            with self.subTest(name):
                self.assertEqual(Page(*words).action(), 'exit')

    def test_any_single_centre_works_for_one_and_two_items(self):
        for y in range(480, 860, 19):
            for x in range(700, 1240, 27):
                with self.subTest(x=x, y=y):
                    self.assertEqual(Page(('30', x, y), ('15000', x+130, y)).action(), 'exit')

    def test_card_art_names_and_labelled_round_total_are_not_paid_evidence(self):
        for extra in (('D', 800, 520), ('首通奖励', 860, 500), ('奖励', 860, 500), ('金币', 860, 700), ('回合9/9', 960, 480),
                      ('难度II3/8', 960, 300)):
            with self.subTest(extra):
                self.assertEqual(Page(*row('30', '15', gap=200), extra).action(), 'exit')

    def test_item_names_sharing_a_character_with_paid_text_do_not_block(self):
        for name in ('空白契约', '行动点', '领主之证', '需求清单', '随机份额', '消毒水', '费洛蒙', '取景框', '扣子'):
            with self.subTest(name):
                self.assertEqual(Page(*row('30', '15', gap=200), (name, 860, 700, 20)).action(), 'exit')

    def test_each_paid_or_confirm_word_blocks_on_its_own(self):
        for word in ('消耗', '耗费', '领取', '取奖', '领奖', '空闲', '行程', '需要', '购买', '3份', '确定', '确认', '取消',
                     '提示', '是否', '退出', '重新挑战', '跳过'):
            for y in (320, 780):
                with self.subTest(word, y=y):
                    self.assertIsNone(Page(*row('30'), (f'某{word}某', 700, y, 20)).action())

    def test_quantity_forms_that_cannot_be_a_share(self):
        """一次领奖最多 300 行程、每份 5 点，份数不超过两位，三位一节的千分位不会是读错的份数。"""
        for text in ('×2', 'x30', '1,000', '+3', '1.5万', '2万'):
            for x, y in ((960, 600), (820, 600), (962, 646)):
                with self.subTest(text=text, x=x, y=y):
                    self.assertEqual(Page((text, x, y)).action(), 'exit')
        for text in ('1,15', '2.15', '2x15', '1×15', '×', '+', '30+', '3O', '1,00', '1.5'):
            for x in (960, 820):
                with self.subTest(text=text, x=x):
                    self.assertIsNone(Page((text, x, 600)).action())

    def test_pointer_glyph_on_the_left_button_is_ignored(self):
        """点「跳过」后指针就停在 (799,989)，会被读成单个字符。"""
        for glyph in ('A', 'K', '个', '1', '/', 'k'):
            for x in (799, 806, 815):
                with self.subTest(glyph=glyph, x=x):
                    self.assertEqual(Page(*row('30'), (glyph, x, 1001, 24)).action(), 'exit')

    def test_other_text_on_a_button_still_blocks(self):
        for text in ('跳过', '退出', '重新挑战', '领取奖励', '消耗:5', '确认', '领', '取', '消', '奖励', 'OK', '15'):
            for x in (585, 830, 1090, 1345):
                with self.subTest(text=text, x=x):
                    self.assertIsNone(Page(*row('30'), (text, x, 989, 16)).action())

    def test_share_is_checked_from_the_heading_down(self):
        # 标题与「获得道具」之间的 N/M 可能是关卡进度；以 y=456 为界。
        for y, action in ((453, 'exit'), (458, None), (480, None), (560, None)):
            with self.subTest(y=y):
                self.assertEqual(Page(*row('30'), ('2/15', 700, y, 20)).action(), action)

    def variants(self, phrase):
        """一次漏读一个字，并可能被分成两段。"""
        for text in {phrase, *(phrase[:i]+phrase[i+1:] for i in range(len(phrase)))}:
            yield (text,)
            yield from ((text[:i], text[i:]) for i in range(1, len(text)))

    def slips(self, phrase, x, y, size=20):
        found = set()
        for parts in self.variants(phrase):
            left, words = x-size*len(phrase)/2, []
            for part in parts:
                words.append((part, left+size*len(part)/2, y, size))
                left += size*len(part)+size
            if Page(*row('30', y=520), *words).action():
                found.add(' '.join(parts))
        return found

    def test_paid_phrases_survive_one_dropped_character_and_one_split(self):
        for phrase in (SENTENCE[0], '消耗:5', '消耗:10', '领取奖励', '需要耗费空闲行程'):
            with self.subTest(phrase):
                self.assertEqual(self.slips(phrase, 800, 760), set())

    def test_known_variants_of_a_guessed_wording_that_slip(self):
        """「剩余 N 份」只是假设的写法，没有画面依据：漏掉数字后与道具名无法区分。"""
        self.assertEqual(self.slips('剩余3份', 800, 760), {'剩余份', '剩 余份', '剩余 份', '剩余 3'})

    def test_known_share_variants_that_read_as_plain_quantities(self):
        """斜线整个漏掉的份数与首通数量无法区分，只能靠费用、说明和按钮文字拦住；main 相同。"""
        self.assertEqual(self.slips('2/15', 800, 760), {'215', '2 15', '21 5'})
        for extra in (SENTENCE, COST):
            self.assertIsNone(Page(('215', 962, 601), extra).action())
        self.assertIsNone(Page(('215', 962, 601), **PAID).action())

    def test_already_claimed_mark_is_accepted_only_after_a_verified_claim(self):
        page = Page(*row('5000'), ('已领取', 960, 700, 20))
        self.assertIsNone(page.action())
        self.assertEqual(page.action(vine_paid_receipt=True), 'exit')
        for text in ('领取', '未领取', '已领取,消耗:5', '领取奖励'):
            with self.subTest(text):
                self.assertIsNone(Page(*row('5000'), (text, 960, 700, 20)).action(vine_paid_receipt=True))

    def test_reason_is_given_only_when_the_buttons_already_say_exit(self):
        for page, reason in ((Page(*row('30'), ('消耗', 700, 700)), '付费'), (Page(*row('30'), SHARE), '份数'),
                             (Page(*row('30')), None), (Page(SHARE, SENTENCE, COST, **PAID), None),
                             (Page(left=None), None)):
            why = []
            page.action(why=why)
            with self.subTest(reason):
                self.assertEqual(len(why), int(reason is not None))
                self.assertIn(reason or '', ''.join(why))

    def test_paid_evidence_anywhere_blocks_exit(self):
        items = row('30', '15', gap=200)
        for text in ('1/15', '2/15', '2|15', '2/', '/15', '/', '消耗:5', '消耗', ':5', '耗5', '领取奖励', '领取',
                     '需要耗费空闲行程领取', '空闲行程', '剩余3份', '3O', '30+', '确定', '提示', '重新挑战', '退出'):
            for x, y in ((420, 600), (962, 601), (1500, 600), (962, 646), (500, 900), (1217, 932), (960, 989),
                         (700, 780)):
                with self.subTest(text=text, x=x, y=y):
                    self.assertIsNone(Page(*items, (text, x, y, 20)).action())
        for text in ('消耗:5', '需要耗费空闲行程领取', '是否购买'):
            with self.subTest(header=text):
                self.assertIsNone(Page(*items, (text, 960, 320)).action())

    def test_any_text_above_the_claim_button_blocks_exit(self):
        for text in ('5', '10', '某'):
            for x in (1090, 1217, 1306, 1390):
                with self.subTest(text=text, x=x):
                    self.assertIsNone(Page(*row('30'), (text, x, 930)).action())

    def test_unread_text_in_the_paid_description_place_blocks_exit(self):
        self.assertIsNone(Page(*row('30'), ('某某', 962, 646)).action())

    def test_narrow_and_whole_page_reads_must_both_be_clean(self):
        """两次读数任一读到付费内容都不点：整页漏读时细读拦住，细读之外由整页拦住。"""
        clean, dirty = Page(*row('30')), {'份数': SHARE, '说明': SENTENCE, '费用': COST}
        for name, word in dirty.items():
            page = Page(*([] if name == '份数' else row('30')), word)
            for whole, narrow in ((clean, page), (page, clean)):
                with self.subTest(name, narrow=narrow is page), \
                        patch.object(vine_skip, '_read', new=lambda f, t, *b: narrow.read(narrow.base, t, *b)):
                    task = SimpleNamespace(ocr=whole.ocr)
                    self.assertIsNone(vine_skip.result_action(clean.base, task))

    def test_whole_page_read_must_confirm_both_buttons(self):
        page = Page(*row('30'))
        for left, right in ((None, '重新挑战'), ('退出', None), ('退', '重新挑战'), ('退出', '领取奖励'),
                            ('重新挑战', '退出'), (None, None)):
            other = Page(left=left, right=right)
            with self.subTest(left=left, right=right), patch.object(vine_skip, '_read', new=page.read):
                task = SimpleNamespace(ocr=other.ocr)
                self.assertIsNone(vine_skip.result_action(page.base, task))

    def test_close_read_of_either_button_must_also_agree(self):
        page = Page(*row('30'))
        for options in (dict(left=None), dict(left='跳过'), dict(right=None), dict(right='领取奖励')):
            other = Page(*row('30'), **options)
            with self.subTest(options), \
                    patch.object(vine_skip, '_read', new=lambda f, t, *b: other.read(other.base, t, *b)):
                self.assertIsNone(vine_skip.result_action(page.base, SimpleNamespace(ocr=page.ocr)))

    def reread(self, name, parts, *extra):
        """细读正常，只有整页复读把已确认的 name 读成 parts（(文字, 在原文中的起始字序)）。"""
        clean = Page(*row('30'), *extra)
        field = {'竞秘成功': 'title', '竞秘胜利': 'title', '获得道具': 'heading', '退出': 'left', '重新挑战': 'right'}[name]
        x, y, size = {'title': (964, 200, 30), 'heading': (961, 413, 32), 'left': (702, 989, 30),
                      'right': (1216, 989, 30)}[field]
        words = [(t, x+size*(at+len(t)/2-len(name)/2), y, size) for t, at in parts if t]
        whole = Page(*row('30'), *extra, *words, **{field: None})
        with patch.object(vine_skip, '_read', new=lambda f, t, *b: clean.read(clean.base, t, *b)):
            return vine_skip.result_action(clean.base, SimpleNamespace(ocr=whole.ocr))

    CONFIRMED = ('竞秘成功', '竞秘胜利', '获得道具', '退出', '重新挑战')

    def test_splitting_a_confirmed_text_never_refuses(self):
        for name in self.CONFIRMED:
            for i in range(1, len(name)):
                with self.subTest(name, at=i):
                    self.assertEqual(self.reread(name, [(name[:i], 0), (name[i:], i)]), 'exit')

    def test_dropping_a_character_only_refuses_for_the_buttons(self):
        """按钮在整页中须读全，这是整页复读有效的凭据；标题和道具标题已由细读确认。"""
        refused = set()
        for name in self.CONFIRMED:
            for i in range(len(name)):
                a, b = name[:i], name[i+1:]
                if self.reread(name, [(a+b, 0)]) is None:
                    refused.add(a+b)
                if a and b and self.reread(name, [(a, 0), (b, i+1)]) is None:
                    refused.add(f'{a} {b}')
        self.assertEqual(refused, {'退', '出', '新挑战', '重挑战', '重新战', '重新挑', '重 挑战', '重新 战'})

    def test_heading_words_outside_the_heading_still_block(self):
        for text in ('获得', '可能获得'):
            for x, y in ((700, 413), (961, 320), (700, 780), (962, 646)):
                with self.subTest(text=text, x=x, y=y):
                    self.assertIsNone(Page(*row('30'), (text, x, y, 20)).action())

    def test_paid_text_over_a_confirmed_text_still_blocks(self):
        for name, at in (('获得道具', (961, 413)), ('退出', (702, 989)), ('重新挑战', (1216, 989))):
            for text in ('可能获得', '领取', '领取奖励', '消耗:5', '需要', '跳过', '领'):
                clean, over = Page(*row('30')), Page(*row('30'), (text, *at, 20))
                for narrow, whole in ((clean, over), (over, clean)):
                    with self.subTest(name, text=text, whole=whole is over), \
                            patch.object(vine_skip, '_read', new=lambda f, t, *b: narrow.read(narrow.base, t, *b)):
                        self.assertIsNone(vine_skip.result_action(clean.base, SimpleNamespace(ocr=whole.ocr)))

    def test_pointer_glyph_merged_into_the_exit_label(self):
        for glyph in ('A', 'K', '个', '1'):
            with self.subTest(glyph):
                self.assertEqual(self.reread('退出', [('退出'+glyph, 0)]), 'exit')
        for text in ('退出领', '退出消', '退出OK', 'A退出', '退出领取'):
            with self.subTest(text):
                self.assertIsNone(self.reread('退出', [(text, 0)]))
        self.assertIsNone(self.reread('重新挑战', [('重新挑战A', 0)]))

    def test_wrong_page_or_buttons_never_exit(self):
        items = row('30', '15', gap=200)
        for name, options in {'失败页': dict(title='竞秘失败'), '回合胜利': dict(title='回合胜利'),
                              '标题被遮': dict(title=None), '道具标题被遮': dict(heading=None),
                              '左右互换': dict(left='重新挑战', right='退出'), '左按钮被遮': dict(left=None),
                              '右按钮被遮': dict(right=None), '右侧仍是领取': dict(right='领取奖励'),
                              '右按钮亮底': dict(light=True)}.items():
            with self.subTest(name):
                self.assertIsNone(Page(*items, **options).action())
        for x in (547, 1055):
            page = Page(*items)
            page.base[959:1019, x:x+319] = 30
            with self.subTest(border=x):
                self.assertIsNone(page.action())

    def test_paid_preview_is_skipped_never_exited_and_needs_every_paid_sign(self):
        self.assertEqual(Page(SHARE, SENTENCE, COST, **PAID).action(), 'skip')
        self.assertIsNone(Page(SHARE, SENTENCE, COST).action())
        for missing in (SHARE, SENTENCE, COST):
            words = [w for w in (SHARE, SENTENCE, COST) if w is not missing]
            with self.subTest(missing[0]):
                self.assertIsNone(Page(*words, **PAID).action())
        self.assertIsNone(Page(*row('30', '15', gap=200), **PAID).action())
        self.assertIsNone(Page(('3/2', 962, 601), SENTENCE, ('消耗:15', 1217, 932), **PAID).action())


class VineSkipTest(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((1080,1920,3),dtype=np.uint8)
        self.words = {
            (880,164,1048,234): ('D','竞秘成功'),
            (880,175,1048,225): ('竞秘成功',),
            (883,371,1040,456): ('获得道具',),
            (620,958,785,1020): ('跳过',),
            (1123,958,1310,1020): ('领取奖励',),
            (899,574,1026,628): ('2/15',),
            (748,623,1176,669): ('有竞秘奖励需要耗费空闲行程领取,可能获得',),
            (1140,907,1295,957): ('消耗:','10'),
        }
        self.enterContext(patch.object(vine_skip, '_read', side_effect=lambda f,t,*b:self.words.get(b,())))
        # 整页复读只在底部为「退出」「重新挑战」时发生；这里只给出两个按钮。
        self.task = SimpleNamespace(ocr=lambda **k: [SimpleNamespace(name=n, x=x, y=y, width=120, height=30)
                                                     for n, x, y in (('退出',650,974), ('重新挑战',1150,974))])
        self.button(547,False)
        self.button(1055,True)

    def button(self,x,light):
        draw_button(self.frame,x,light)

    def test_skip_avoids_title_decoration_and_checks_variable_quantity(self):
        self.assertEqual(vine_skip.result_action(self.frame,self.task), 'skip')
        self.words[(899,574,1026,628)] = ('15/15',)
        self.words[(1140,907,1295,957)] = ('消耗:','75')
        self.assertEqual(vine_skip.result_action(self.frame,self.task), 'skip')
        self.words[(880,175,1048,225)] = ('D','竞秘成功')
        self.assertIsNone(vine_skip.result_action(self.frame,self.task))

    def test_skip_requires_both_complete_labels(self):
        for left, right in (((), ('领取奖励',)), (('跳',), ('领取奖励',)),
                            (('跳过',), ()), (('跳过',), ('奖励',))):
            with self.subTest(left=left, right=right):
                self.words[(620,958,785,1020)] = left
                self.words[(1123,958,1310,1020)] = right
                self.assertIsNone(vine_skip.result_action(self.frame,self.task))

    def test_exit_requires_preview_and_consumption_removed(self):
        self.words[(620,958,785,1020)] = ('退出',)
        self.words[(1123,958,1310,1020)] = ('重新挑战',)
        for box in ((899,574,1026,628),(748,623,1176,669),(1140,907,1295,957)):
            self.words[box] = ()
        self.button(1055,False)
        self.assertEqual(vine_skip.result_action(self.frame,self.task), 'exit')
        self.words[(620,958,785,1020)] = ('退',)
        self.assertIsNone(vine_skip.result_action(self.frame,self.task))
        self.words[(620,958,785,1020)] = ('退出',)
        self.words[(1140,907,1295,957)] = ('消耗:','5')
        self.assertIsNone(vine_skip.result_action(self.frame,self.task))

    def test_exit_only_accepts_empty_or_plain_digits_in_quantity_box(self):
        self.words[(620,958,785,1020)] = ('退出',)
        self.words[(1123,958,1310,1020)] = ('重新挑战',)
        self.words[(748,623,1176,669)] = ()
        self.words[(1140,907,1295,957)] = ()
        self.button(1055,False)
        for qty in ((), ('30',), ('30000',)):
            with self.subTest(accept=qty):
                self.words[(899,574,1026,628)] = qty
                self.assertEqual(vine_skip.result_action(self.frame,self.task), 'exit')
        for qty in (('3O',), ('2|15',), ('2/15',), ('消耗:5',), ('0',), ('030',), ('30+',)):
            with self.subTest(reject=qty):
                self.words[(899,574,1026,628)] = qty
                self.assertIsNone(vine_skip.result_action(self.frame,self.task))

    def test_wrong_cost_is_unknown(self):
        self.words[(1140,907,1295,957)] = ('消耗:','15')
        self.assertIsNone(vine_skip.result_action(self.frame,self.task))

    def test_appearance_and_success_title_are_required(self):
        self.button(547,True)
        self.assertIsNone(vine_skip.result_action(self.frame,self.task))
        self.button(547,False)
        self.words[(880,175,1048,225)] = ('竞秘失败',)
        self.assertIsNone(vine_skip.result_action(self.frame,self.task))

    def test_missing_button_border_does_not_return_an_action(self):
        self.frame[959:1019,547:866] = 30
        self.assertIsNone(vine_skip.result_action(self.frame,self.task))
