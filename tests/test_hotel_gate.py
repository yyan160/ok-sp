"""旅馆里开着的门的合成测试：静止的假房间里画上会动的门洞、火苗和人，不含游戏截图，不能代替实机画面。"""
import unittest

import cv2
import numpy as np

from src.daily_flow.modules.hotel_gate import Gates
from src.resolution import normalize_frame

GOLD, BLUE, SILVER = (90, 190, 255), (255, 200, 120), (225, 225, 230)
DOOR = 1100, 240, 1260, 640                          # 左、上、右、下


def room(dx=0):
    """静止的墙和地板。dx 是镜头转过去多少像素。"""
    rng = np.random.default_rng(5)
    image = cv2.resize(rng.integers(20, 130, (68, 130, 3), np.uint8), (2080, 1088), interpolation=cv2.INTER_CUBIC)
    return image[:1080, 80+dx:2000+dx].copy()


def film(image, rng, box, colour=SILVER, edge=20):
    """门洞里一直在动的膜：两侧内边和地上那条最亮，中间半透明、几乎看不出在动。"""
    left, top, right, bottom = box
    small = rng.uniform(.25, 1, ((bottom-top)//10, (right-left)//10, 1))*np.array(colour)
    light = cv2.resize(small, (right-left, bottom-top), interpolation=cv2.INTER_LINEAR)
    inside = np.zeros((bottom-top, right-left), bool)
    inside[:-edge, edge:-edge] = True
    spot = image[top:bottom, left:right]
    spot[~inside] = light[~inside]


class GatesTest(unittest.TestCase):
    def watch(self, draw, count=5, size=(1920, 1080), **more):
        """同一个地方连看几张，返回每张的结果；draw(第几张, 随机数) 给出画面。"""
        gates, rng = Gates(), np.random.default_rng(9)
        return [gates(normalize_frame(cv2.resize(draw(n, rng), size, interpolation=cv2.INTER_AREA)), **more) for n in range(count)]

    def doors(self, *boxes, dx=lambda n: 0, **more):
        def draw(n, rng):
            image = room(dx(n))
            for box in boxes:
                film(image, rng, (box[0]-dx(n), box[1], box[2]-dx(n), box[3]), **more)
            return image
        return draw

    def assertGate(self, gate, box):
        self.assertLess(abs(gate.x-(box[0]+box[2])/2), 20)
        self.assertLess(abs(gate.y-box[3]), 20)
        self.assertLess(abs(gate.wide-(box[2]-box[0])), 40)

    def test_open_door_is_seen_in_the_third_picture_whatever_its_colour(self):
        for size in ((3840, 2160), (2560, 1440), (1920, 1080), (1280, 720)):
            for colour in (GOLD, BLUE, SILVER):
                with self.subTest(size=size, colour=colour):
                    first, second, third = self.watch(self.doors(DOOR, colour=colour), 3, size)
                    self.assertEqual((first, second), (None, None))
                    self.assertEqual(len(third), 1)
                    self.assertGate(third[0], DOOR)

    def test_nearer_door_comes_first(self):
        far, near = (300, 330, 400, 600), (1300, 160, 1540, 760)
        found = self.watch(self.doors(far, near), 3)[-1]
        self.assertEqual(len(found), 2)
        for gate, box in zip(found, (near, far)):
            self.assertGate(gate, box)

    def test_nothing_moves_means_no_door(self):
        """关着的门、窗、画、前台和电话都不动：第二张就知道，不用多看。"""
        self.assertEqual(self.watch(lambda n, rng: room(), 3), [None, (), ()])

    def test_camera_has_to_stand_still(self):
        looks = self.watch(self.doors(DOOR, dx=lambda n: 6*min(n, 2)), 5)
        self.assertEqual(looks[:4], [None]*4)
        self.assertGate(looks[4][0], (DOOR[0]-12, DOOR[1], DOOR[2]-12, DOOR[3]))
        gates, rng = Gates(), np.random.default_rng(9)
        self.assertIsNone(gates(self.doors(DOOR)(0, rng)))
        self.assertIsNone(gates(self.doors(DOOR)(1, rng)))
        self.assertIsNone(gates(cv2.flip(self.doors(DOOR)(2, rng), 1)))      # 转到了别处：前面几张不算

    def test_other_moving_things_are_not_doors(self):
        flame, table, herself, words = (1200, 250, 1240, 310), (1000, 700, 1300, 760), (560, 300, 760, 1000), (40, 180, 300, 330)
        for name, box in (('墙上的火', flame), ('矮而宽', table), ('自己', herself), ('左上角的字', words)):
            with self.subTest(name):
                def draw(n, rng):
                    image = room()
                    film(image, rng, box, GOLD, edge=(box[2]-box[0])//2)
                    return image
                self.assertFalse(self.watch(draw)[-1])

    def test_glowing_ring_on_the_wall_is_not_a_door(self):
        """门旁边常挂着吊环，紫光一直在转；离得远时也在地平线附近。"""
        for size in (32, 40, 64, 88):
            with self.subTest(size=size):
                def draw(n, rng):
                    image = room()
                    cv2.ellipse(image, (1168, 440-size//2), (size//2,)*2, 0, 0, 360, (255, 90+int(rng.integers(120)), 120), -1)
                    return image
                self.assertFalse(self.watch(draw)[-1])

    def test_what_changes_only_once_is_not_a_door(self):
        """火灭了、字消失了、对话框收起、门刚打开：那一处只变一次，前后都不动。"""
        for gone in (True, False):
            with self.subTest(gone=gone):
                def draw(n, rng):
                    image = room()
                    if (n == 0) == gone:
                        film(image, np.random.default_rng(3), DOOR)
                    return image
                self.assertFalse(any(self.watch(draw)))

    def test_merchant_in_the_supply_room_is_not_a_door(self):
        """她站着时只有上半身在动，底边离地面很远；补给房不大，门的底边都在画面更下面。"""
        body = (1180, 300, 1260, 500)
        self.assertFalse(self.watch(self.doors(body), near=True)[-1])
        self.assertGate(self.watch(self.doors(DOOR), near=True)[-1][0], DOOR)


if __name__ == '__main__':
    unittest.main()
