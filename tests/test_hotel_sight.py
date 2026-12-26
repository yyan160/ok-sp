"""旅馆里看标记的合成测试。标记、按键和左上角的字用识别模板画到假的室内画面上，不含游戏截图，不能代替实机画面。"""
from functools import lru_cache
from unittest.mock import patch
import unittest

import cv2
import numpy as np

from src.daily_flow.modules import hotel_sight as sight
from src.daily_flow.modules.hotel_walk import ARRIVED, GATE, ChestSearch, Door
from src.resolution import normalize_frame

SIZES = ((3840, 2160), (2560, 1440), (1920, 1080))
FIGHT, ELITE, BOSS, HARD, SHOP, EVENT, GIFT, LEAVE, TABLE = range(9)    # 标记模板的各行
LEFT, RIGHT = (0, 115, 132, 164), (132, 115, 264, 164)  # 名字的前半、后半在模板那一行里的位置
SWORDS = (0, 0, 264, 96)                                # 图标
BEAM = (0, 0, 264, 34)                                  # 图标被横梁挡住的上沿


@lru_cache(maxsize=1)
def room():
    """4K 的假房间：明暗起伏的墙、亮的灯和短的白色装饰线。"""
    rng = np.random.default_rng(3)
    image = cv2.resize(rng.integers(15, 100, (54, 96, 3), np.uint8), (3840, 2160), interpolation=cv2.INTER_CUBIC)
    for x, y in rng.integers((900, 60), (3700, 900), (14, 2)).tolist():
        cv2.circle(image, (x, y), int(rng.integers(12, 40)), (150, 215, 255), -1)
    for x, y, a, b in rng.integers((900, 60, -80, -80), (3700, 1000, 80, 80), (40, 4)).tolist():
        cv2.line(image, (x, y), (x+a, y+b), (225, 230, 230), 3)
    return image


def paint(image, picture, x, y, k, solid):
    """把灰度图的左上角放在 (x, y)、放大 k 倍画上去；solid 时 0 以外都盖住原来的画面，否则只让画面变亮。"""
    small = cv2.resize(picture, None, fx=k, fy=k, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_LINEAR)
    x, y = round(x), round(y)
    small = small[max(0, -y):]
    y = max(0, y)
    spot = image[y:y+small.shape[0], x:x+small.shape[1]]
    small = np.repeat(small[:spot.shape[0], :spot.shape[1], None], 3, axis=2)
    spot[:] = np.where(small > 0, small, spot) if solid else np.maximum(small, spot)


def mark(image, row, x, y, size, hide=()):
    """名字中心在 (x, y)、每个字 size 像素的标记（1920×1080 坐标）；hide 里的几块不画。"""
    k = image.shape[1]/1920
    picture = sight._picture(sight.MARKS)[row*sight.ROW:(row+1)*sight.ROW].copy()
    for left, top, right, bottom in hide:
        picture[top:bottom, left:right] = 0
    scale = size*k/sight.FULL
    icon, name = picture[:96], picture[96:]
    paint(image, icon, x*k-132*scale, y*k-140*scale, scale, True)
    paint(image, name, x*k-132*scale, y*k-44*scale, scale, False)


def unknown_fight(x, y, size):
    """「激励战斗」：前两个字不在任何门名里，图标和「战斗」一样。"""
    return ((FIGHT, x, y, size, (LEFT, RIGHT)), (ELITE, x, y, size, (LEFT, SWORDS)), (GIFT, x-2*size, y, size, (LEFT, SWORDS)))


def hud(image, number='4', behind=None, dx=0, prompt=True, gap=0.):
    """左上角的房间号和「选择一扇门进入下一房间」，字都有黑边；behind 是字后面的亮度，gap 是每个字比模板多隔多远。"""
    k = image.shape[1]/1920
    if behind is not None:
        image[round(140*k):round(340*k), :round(330*k)] = behind
    for text, x, shade in ((number, 52, 255), ('/12', 52+22*len(number), 170)):
        for wide, colour in ((6, 0), (3, shade)):
            cv2.putText(image, text, (round((x+dx)*k), round(180*k)), cv2.FONT_HERSHEY_SIMPLEX, 1.1*k, (colour,)*3, round(wide*k))
    if prompt:
        for n in range(11):
            left, right = round(2+20.4*n), round(22.4+20.4*n)
            paint(image, sight._picture(sight.PROMPT)[:, left:right], (78+dx+left+gap*n)*k, 294*k, k, True)


def view(*marks, size=(1920, 1080), key=None, **words):
    """一张画面：几个标记加左上角的字，换成识别用的大小。key 是 F 键的上边，没有提示时不给。"""
    image = cv2.resize(room(), size, interpolation=cv2.INTER_AREA)
    for m in marks:
        mark(image, *m)
    if key:
        k = size[0]/1920
        paint(image, np.maximum(sight._picture(sight.KEY), 1), 928*k, key*k, k, True)
    hud(image, **words)
    return normalize_frame(image)


class DoorEyesTests(unittest.TestCase):
    def setUp(self, kind=None, shop=None):
        self.now, self.frame = 0., None
        self.eyes = sight.DoorEyes(lambda: self.frame, None, kind, lambda: self.now, shop=shop)

    def see(self, frame, door=None):
        self.frame, self.now = frame, self.now+1/15
        return self.eyes(door)

    def assertDoors(self, look, *doors, near=3):
        """认出的门标与 (种类, x, y) 一一对应，位置差不超过 near 像素。"""
        found = sorted(look.doors, key=lambda d: d.x)
        self.assertEqual([d.kind for d in found], [d[0] for d in doors])
        for door, (_, x, y) in zip(found, doors):
            self.assertLess(max(abs(door.x-x), abs(door.y-y)), near)

    # ---- 站着认整张画面 ----
    def test_every_kind_is_found_at_all_resolutions(self):
        for size in SIZES:
            with self.subTest(size=size):
                self.setUp()
                look = self.see(view((FIGHT, 560, 400, 13), (ELITE, 960, 300, 18), (SHOP, 1450, 130, 25), size=size))
                self.assertDoors(look, ('战斗门', 560, 400), ('精英门', 960, 300), ('补给门', 1450, 130))
                self.assertTrue(look.full and look.here)
                look = self.see(view((BOSS, 520, 330, 16), (EVENT, 960, 380, 14), (HARD, 1450, 250, 22), size=size))
                self.assertDoors(look, ('首领门', 520, 330), ('事件门', 960, 380), ('精英门', 1450, 250))

    def test_far_door_near_the_horizon(self):
        look = self.see(view((HARD, 930, 531, 12)))
        self.assertDoors(look, ('精英门', 930, 531))
        look = self.see(view((HARD, 955, 525, 13)), look.doors[0])
        self.assertDoors(look, ('精英门', 955, 525))

    def test_far_door_among_other_words(self):
        page = view((FIGHT, 1250, 535, 13), (GIFT, 1100, 530, 14), key=510)
        enemy = sight._picture('sp_auto_training_wolf_1920x1080_551_307.png')
        paint(page, enemy, 700, 520, .6, True)
        self.assertDoors(self.see(page), ('战斗门', 1250, 535))
        self.assertFalse(self.eyes.shop)

    def test_fight_door_with_an_unknown_longer_name_is_found_at_its_centre(self):
        for size in SIZES:
            with self.subTest(size=size):
                self.setUp()
                look = self.see(view(*unknown_fight(700, 200, 18), (FIGHT, 1300, 230, 17), size=size))
                self.assertDoors(look, ('战斗门', 700, 200), ('战斗门', 1300, 230))
                door = look.doors[0] if look.doors[0].x < 1000 else look.doors[1]
                for x, y, chars in ((730, 150, 20), (760, 90, 24), (790, 30, 29)):     # 最后一步图标已经出了画面
                    look = self.see(view(*unknown_fight(x, y, chars), size=size), Door('战斗门', x-8, y+10, door.size))
                    self.assertDoors(look, ('战斗门', x, y))
                    door = look.doors[0]

    def test_start_device_is_any_fight_mark(self):
        self.setUp(sight.START)
        look = self.see(view(*unknown_fight(1300, 120, 32), (SHOP, 600, 300, 18), key=548))
        self.assertDoors(look, (sight.START, 1300, 120))
        self.assertTrue(look.here and look.prompt)

    def test_start_device_is_followed_while_walking_to_it(self):
        for size in SIZES:
            with self.subTest(size=size):
                self.setUp(sight.START)
                door = self.see(view(*unknown_fight(1300, 120, 24), size=size)).doors[0]
                self.assertDoors(self.see(view(*unknown_fight(1250, 100, 26), size=size), door), (sight.START, 1250, 100))
                self.setUp(sight.START)                       # 还没有整张认过，只有上一步给的位置
                self.assertDoors(self.see(view((FIGHT, 1250, 100, 18), size=size), door), (sight.START, 1250, 100))

    def test_half_of_the_name_is_enough(self):
        look = self.see(view((ELITE, 560, 320, 17, (LEFT,)), (SHOP, 960, 370, 17, (RIGHT,)), (EVENT, 1450, 330, 17, (LEFT,))))
        self.assertDoors(look, ('精英门', 560, 320), ('补给门', 960, 370), ('事件门', 1450, 330))
        self.setUp()
        self.assertDoors(self.see(view((BOSS, 960, 330, 17, (RIGHT,)))), ('首领门', 960, 330))

    def test_icon_alone_counts_from_the_second_look_on(self):
        """名字认不出来，图标上沿又被厂房大门的横梁挡住：第一张照平常的认法没有，站在原地的第二张单独认图标。"""
        rows = (FIGHT, 560, '战斗门'), (ELITE, 900, '精英门'), (SHOP, 1240, '补给门'), (EVENT, 1580, '事件门')
        for size in (*SIZES, (1280, 720)):
            with self.subTest(size=size):
                self.setUp()
                page = view(*((row, x, 330, 18, (LEFT, RIGHT, BEAM)) for row, x, _ in rows), size=size)
                self.assertDoors(self.see(page))
                self.assertDoors(self.see(page), *((kind, x, 330) for _, x, kind in rows))
        self.setUp()
        page = view((HARD, 960, 330, 18, (LEFT, BEAM)))                      # 图标和「战斗」一样，看后面的「困难」
        self.see(page)
        self.assertDoors(self.see(page), ('精英门', 960, 330))

    def test_fight_door_whose_name_is_covered_is_seen_beside_other_doors(self):
        """宝箱房里「住宿激励」的标记盖住「战斗」两个字，只认出旁边的「战斗·困难」，就去打难的了。"""
        for size in (*SIZES, (1280, 720)):
            for row, kind in ((HARD, '精英门'), (EVENT, '事件门')):
                with self.subTest(size=size, kind=kind):
                    self.setUp()
                    look = self.see(view((row, 953, 407, 19), (FIGHT, 1303, 403, 19.5, (LEFT, RIGHT)), (GIFT, 1300, 444, 18), size=size))
                    self.assertDoors(look, (kind, 953, 407), ('战斗门', 1303, 403))

    def film(self, seed, *marks):
        """一扇大门，整片都是亮的、一直在动的膜，名字像游戏里那样叠在膜上。"""
        page = cv2.resize(room(), (1920, 1080), interpolation=cv2.INTER_AREA)
        light = np.random.default_rng(seed).uniform(60, 240, (12, 16, 1)).astype(np.uint8)
        page[290:540, 1000:1320] = cv2.resize(light, (320, 250), interpolation=cv2.INTER_CUBIC)[..., None]
        words = np.zeros_like(page)
        for m in marks:
            mark(words, *m)
        page = (page+(255.-page)*(words/255.)).astype(np.uint8)
        hud(page)
        return page

    def test_name_on_the_bright_film_is_read_against_what_is_around_it(self):
        for row, kind in ((FIGHT, '战斗门'), (EVENT, '事件门')):
            with self.subTest(kind):
                self.setUp()
                first, second = (self.see(self.film(seed, (row, 1160, 330, 16, (SWORDS,)))) for seed in (1, 9))
                self.assertDoors(first)
                self.assertDoors(second, (kind, 1160, 330))
        self.setUp()
        for seed in range(4):                                                # 膜上没有字时，光纹不会认成字
            self.assertDoors(self.see(self.film(seed)))

    def test_merchant_is_not_a_door(self):
        self.assertDoors(self.see(view((SHOP, 1200, 110, 26))), ('补给门', 1200, 110))
        self.setUp()
        self.assertDoors(self.see(view((SHOP, 640, 335, 26), (ELITE, 960, 360, 17))), ('精英门', 960, 360))
        # 离远以后商人的字和门标一样大，见过一次就记得这间房里有商人
        self.assertDoors(self.see(view((SHOP, 640, 380, 17), (ELITE, 960, 360, 17))), ('精英门', 960, 360))

    # ---- 房间里的东西 ----
    def test_each_thing_is_found_alone(self):
        things = ('住宿激励', GIFT, 380, 13), ('退房离店', LEAVE, 170, 25), ('恢复生命值', TABLE, 420, 24), ('补给商店', SHOP, 330, 26)
        for kind, row, y, letter in things:
            for size in SIZES:
                with self.subTest(kind=kind, size=size):
                    self.setUp(kind)
                    look = self.see(view((row, 960, y, letter), (ELITE, 1400, 300, 17), (FIGHT, 560, 300, 17), size=size))
                    self.assertDoors(look, (kind, 960, y))
                    self.assertTrue(look.full and look.here)
            others = [(r, 500+300*n, h, s) for n, (_, r, h, s) in enumerate(t for t in things if t[1] != row)]
            self.setUp(kind)
            self.assertDoors(self.see(view(*others)))                        # 只有别的东西
            self.setUp()
            self.assertDoors(self.see(view((row, 960, y, letter))))          # 找门时都不算门

    def test_exit_at_the_other_end_of_the_hall(self):
        """12-25 实机：四十米左右的「退房离店」每个字不到十像素。"""
        for size in SIZES:
            with self.subTest(size=size):
                self.setUp('退房离店')
                self.assertDoors(self.see(view((LEAVE, 868, 344, 9.5), size=size)), ('退房离店', 868, 344))

    def test_low_marks_when_looking_up_across_the_hall(self):
        """镜头稍微仰起，远处的名字就会落在画面下半边。走近时还要跟得上。"""
        for size in (*SIZES, (1366, 768), (1280, 720)):
            for row, kind, y in ((GIFT, '住宿激励', 591), (LEAVE, '退房离店', 552)):
                with self.subTest(size=size, kind=kind):
                    self.setUp(kind)
                    look = self.see(view((row, 1368, y, 13), size=size))
                    self.assertDoors(look, (kind, 1368, y))
                    page = view((row, 957, 505, 19), size=size)
                    self.assertDoors(self.see(page, look.doors[0]), (kind, 957, 505))

    def test_last_room_search_walks_to_a_low_chest_mark(self):
        self.setUp('住宿激励')
        search = ChestSearch()
        search.decide(self.see(view(number='12', prompt=False)))
        look = self.see(view((GIFT, 960, 591, 13), number='12', prompt=False))
        self.assertDoors(look, ('住宿激励', 960, 591))
        step = search.decide(look)
        self.assertTrue(search.found)
        self.assertEqual((step.action, step.reason), ('w', '走向住宿激励'))
        near = self.see(view(key=548, number='12', prompt=False), search.door)
        self.assertEqual(search.decide(near, walking=True).action, ARRIVED)

    def test_prompt_text_is_not_a_low_mark(self):
        self.setUp('退房离店')
        name = LEAVE, 1101, 563, 20, (SWORDS,)
        look = self.see(view(name, key=548))
        self.assertTrue(look.prompt)
        self.assertDoors(look)
        self.assertDoors(self.see(view(name, (LEAVE, 1368, 552, 13), key=548)), ('退房离店', 1368, 552))

    def test_chest_name_at_the_right_edge_over_a_lamp(self):
        for size in (*SIZES, (1280, 720)):
            with self.subTest(size=size):
                self.setUp('住宿激励')
                page = view((GIFT, 1847, 228, 35), size=size)
                lamp = page[204:250, 1770:1810]
                lamp[:] = np.maximum(lamp, 170)
                self.assertDoors(self.see(page), ('住宿激励', 1847, 228))

    def test_shop_means_the_merchant_and_not_a_door(self):
        self.setUp('补给商店')
        self.assertDoors(self.see(view((SHOP, 1400, 250, 18), (SHOP, 1200, 110, 26))))
        self.assertDoors(self.see(view((SHOP, 1400, 250, 18), (SHOP, 640, 260, 26))), ('补给商店', 640, 260))
        self.assertDoors(self.see(view((SHOP, 1140, 110, 45))), ('补给商店', 1140, 110))      # 站到她面前

    def test_low_shop_mark_is_a_door_where_there_is_no_merchant(self):
        """12-25 实机：打完的大厅里，远处补给门的标记和商人头上的一样低，环视三圈都没认它。"""
        page = view((SHOP, 1106, 319, 20.5))
        for shop, doors in ((None, ()), (True, ()), (False, [('补给门', 1106, 319)])):
            with self.subTest(shop=shop):
                self.setUp(shop=shop)
                self.assertDoors(self.see(page), *doors)
        self.assertDoors(self.see(view((SHOP, 1100, 250, 28), (TABLE, 420, 330, 24))), ('补给门', 1100, 250))

    def test_walking_up_to_a_thing(self):
        self.setUp('恢复生命值')
        self.see(view((TABLE, 860, 427, 22)))
        for x, y, size, hide in ((900, 424, 25, ()), (980, 412, 30, (LEFT,)), (1090, 397, 38, ()), (1200, 382, 46, ())):
            self.assertDoors(self.see(view((TABLE, x, y, size, hide)), Door('恢复生命值', x-40, y+6)), ('恢复生命值', x, y))

    def test_f_key_is_reported_only_for_things(self):
        for size, key in zip(SIZES, (548, 510, 548)):                        # 一行的提示；两行时的上面一行
            with self.subTest(size=size, key=key):
                page = view(size=size, key=key)
                self.setUp('恢复生命值')
                self.assertTrue(self.see(page).prompt)
                self.setUp()
                self.assertFalse(self.see(page).prompt)
        self.setUp('恢复生命值')
        self.assertFalse(self.see(view()).prompt)

    # ---- 跟着一扇门走 ----
    def test_following_up_to_the_door(self):
        """门标越来越大，最后几张一下跳上去一百多像素；预计的位置总差一截。"""
        path = [(954, 366, 14), (950, 341, 15), (940, 300, 17), (925, 246, 19), (900, 170, 23), (842, 61, 28)]
        self.see(view((FIGHT, *path[0])))
        for (x0, y0, _), (x, y, size) in zip(path, path[1:]):
            guess = Door('战斗门', (x0+x)/2, (y0+y)/2)
            look = self.see(view((FIGHT, x, y, size)), guess)
            self.assertDoors(look, ('战斗门', x, y))
            self.assertTrue(look.here and not look.full)
        self.assertDoors(self.see(view(), Door('战斗门', 830, 20)))           # 门标已经出了画面

    def test_covered_door_is_not_guessed_and_comes_back(self):
        self.see(view((SHOP, 960, 340, 16)))
        guess = Door('补给门', 962, 335)
        self.assertDoors(self.see(view((SHOP, 960, 330, 17, (LEFT, RIGHT))), guess), ('补给门', 960, 330))   # 图标还看得见
        self.assertDoors(self.see(view(), guess))
        self.assertDoors(self.see(view((SHOP, 960, 326, 17)), guess), ('补给门', 960, 326))
        self.assertDoors(self.see(view((SHOP, 960, 324, 17, (LEFT, RIGHT, BEAM))), guess), ('补给门', 960, 324))
        self.see(view(*unknown_fight(700, 200, 18)))                         # 「激励战斗」的图标是借来的
        self.assertDoors(self.see(view(), Door('战斗门', 700, 195)))

    def test_wrong_prediction_finds_the_door_elsewhere(self):
        self.see(view((ELITE, 700, 350, 16)))
        self.assertDoors(self.see(view((ELITE, 1300, 340, 16)), Door('精英门', 900, 345)), ('精英门', 1300, 340))

    def test_other_doors_are_not_followed(self):
        self.see(view((FIGHT, 700, 340, 18), (HARD, 1200, 340, 18)))
        guess = Door('精英门', 1195, 335)
        self.assertDoors(self.see(view((FIGHT, 700, 335, 18), (HARD, 1200, 335, 18)), guess), ('精英门', 1200, 335))
        self.assertDoors(self.see(view((FIGHT, 700, 335, 18)), guess))
        self.setUp()
        self.see(view((FIGHT, 700, 340, 18), (FIGHT, 1200, 340, 18)))         # 两扇同样的门：跟预计位置旁边那扇
        self.assertDoors(self.see(view((FIGHT, 700, 335, 19), (FIGHT, 1200, 335, 18)), Door('战斗门', 1190, 337)),
                         ('战斗门', 1200, 335))

    def test_door_outside_the_picture_is_not_searched(self):
        self.see(view((FIGHT, 960, 340, 18)))
        for x, y in ((-9999, 0), (2100, 300), (900, -30)):
            look = self.see(view((FIGHT, 960, 340, 18)), Door('战斗门', x, y))
            self.assertEqual((look.doors, look.here, look.full), ((), True, False))

    # ---- 门标认不出来，只看得到门洞 ----
    def doorway(self, rng, *marks):
        """右边一扇开着的门：两侧内边和地上那条亮边每张都不一样，里面看得见下一间。"""
        page = view(*marks)
        light = cv2.resize(rng.integers(60, 255, (40, 16, 3), np.uint8), (160, 400), interpolation=cv2.INTER_LINEAR)
        light[:-20, 20:-20] = page[240:620, 1120:1240]
        page[240:640, 1100:1260] = light
        return page

    def test_doorway_counts_only_when_no_mark_is_read(self):
        rng = np.random.default_rng(4)
        looks = [self.see(self.doorway(rng)) for _ in range(3)]
        self.assertEqual([look.gates for look in looks[:2]], [None, None])
        (gate,), saw = looks[2].gates, looks[2].saw
        self.assertLess(max(abs(gate.x-1180), abs(gate.y-640)), 20)
        self.assertEqual((looks[2].doors, saw[2]), ((), gate.score))
        self.assertLess(max(saw[:2]), sight.SURE)
        look = self.see(self.doorway(rng, (FIGHT, 700, 300, 18)))
        self.assertDoors(look, ('战斗门', 700, 300))
        self.assertEqual((look.gates, look.saw), ((), ()))
        self.setUp('退房离店')                                               # 找东西时不看门洞
        self.assertEqual([self.see(self.doorway(rng)).gates for _ in range(3)], [()]*3)

    def test_merchant_standing_close_is_not_a_doorway(self):
        """买完东西时她就在旁边，裙摆一直在动，底边和门洞一样低：看她头上的标记。"""
        rng = np.random.default_rng(4)
        for x, doorways in ((1120, 0), (640, 1)):
            with self.subTest(x=x):
                self.setUp()
                looks = [self.see(self.doorway(rng, (SHOP, x, 200, 30))) for _ in range(3)]
                self.assertEqual((looks[-1].doors, len(looks[-1].gates)), ((), doorways))

    def test_walking_to_a_doorway_reads_any_mark_above_it(self):
        self.see(view())
        for row, kind in ((FIGHT, '战斗门'), (HARD, '精英门'), (SHOP, '补给门'), (EVENT, '事件门')):
            look = self.see(view((row, 1300, 250, 18)), Door(GATE, 1200, 300))
            self.assertDoors(look, (kind, 1300, 250))
            self.assertFalse(look.full)
        look = self.see(view((EVENT, 1300, 250, 18, (LEFT, RIGHT, BEAM))), Door(GATE, 1200, 300))     # 只看得到图标
        self.assertDoors(look, ('事件门', 1300, 250))
        self.assertDoors(self.see(view((FIGHT, 500, 250, 18), (SHOP, 1200, 400, 26)), Door(GATE, 1200, 300)))    # 别处的门、商人

    # ---- 还在不在这间房 ----
    def test_here_ignores_what_is_behind_the_words(self):
        for behind, dx in ((0, 0), (235, 3), (90, -5), (180, 25), ((120, 200, 255), -25), (None, 0)):
            with self.subTest(behind=behind, dx=dx):
                self.assertTrue(self.see(view(behind=behind, dx=dx)).here)

    def test_here_with_the_letter_spacing_of_every_window_size(self):
        """真的 1080p 窗口里整句比 4K 缩小的短 5 像素，1366×768 的长 6 像素。整句一起比只有三成像，人就站着不走。"""
        for size, gap in (((1920, 1080), -.5), ((2560, 1440), -.2), ((1366, 768), .6), ((1280, 720), .5)):
            with self.subTest(size=size, gap=gap):
                self.setUp()
                self.assertTrue(self.see(view(size=size, gap=gap)).here)
                self.assertFalse(self.see(view(size=size, gap=gap, number='5')).here)

    def test_here_ends_with_the_next_room_or_another_page(self):
        self.see(view())
        self.assertFalse(self.see(view(number='5')).here)                    # 提示不变，房间号变了
        self.assertTrue(self.see(view()).here)
        page = view()
        page[290:322, 70:320] = room()[580:644:2, 140:640:2]                 # 弹出别的页面，提示没了
        self.assertFalse(self.see(page).here)
        self.assertFalse(self.see(np.full((1080, 1920, 3), 255, np.uint8)).here)

    def test_the_next_number_does_not_hide_the_door(self):
        """脚碰到门槛房号就变，人可能还在门外：门标照样要认，另外说明房号已经变了。

        图没比上时看读到的字：还读得出房号，又不是下一间的，就还在这间房。"""
        self.eyes.ahead = lambda frame: self.read == (5, 12)
        gone = {'prompt': False}
        with patch.object(sight, 'counter', lambda frame, task: self.read):
            for number, words, self.read, expected in (
                    ('4', {}, None, (True, False)), ('5', {}, (5, 12), (True, True)), ('5', gone, (5, 12), (True, True)),
                    ('4', gone, (4, 12), (True, False)), ('4', gone, None, (False, False))):
                look = self.see(view((FIGHT, 900, 170, 23), number=number, **words))
                self.assertEqual((look.here, look.next), expected)
                self.assertDoors(look, ('战斗门', 900, 170))

    def test_here_for_things_needs_only_the_room_number(self):
        self.setUp('退房离店')
        last = dict(number='12', prompt=False)                               # 最后一间提示的是另一句话
        self.assertFalse(self.see(np.full((1080, 1920, 3), 40, np.uint8)).here)    # 开始时别的页面还没关
        for page, here in ((view(**last), True), (view(key=548, **last), True), (view(number='11', prompt=False), False),
                           (np.full((1080, 1920, 3), 40, np.uint8), False), (view(**last), True)):
            self.assertEqual(self.see(page).here, here)

    # ---- 动没动 ----
    def test_still_only_when_the_scene_does_not_move(self):
        page = view()

        def shifted(n):
            return np.roll(page, (-n, 3*n), (0, 1))
        self.assertEqual([self.see(shifted(n)).still for n in range(5)], [False]*5)
        blocked = shifted(4)
        looks = []
        for n in range(6):                                                   # 被挡住：只有人物的手脚在动
            blocked = blocked.copy()
            cv2.circle(blocked, (640+12*n, 600), 50, (40*n, 90, 200), -1)
            looks.append(self.see(blocked).still)
        self.assertEqual(looks[-3:], [True]*3)

    def test_turn_uses_new_picture_with_room_number(self):
        look = self.see(view())
        self.frame = view(dx=2)
        self.assertIs(look.fresh(), self.frame)
        self.frame = np.zeros_like(self.frame)
        self.assertIsNone(look.fresh())
        self.eyes.ahead = lambda frame: True     # 刚碰到门口的光，房号已经是下一间：人还在门口，照样要核对转角
        self.assertIs(look.fresh(), self.frame)

    def test_capture_errors_pass_through(self):
        def broken():
            raise RuntimeError('没有画面')
        with self.assertRaisesRegex(RuntimeError, '没有画面'):
            sight.DoorEyes(broken, None)()


if __name__ == '__main__':
    unittest.main()
