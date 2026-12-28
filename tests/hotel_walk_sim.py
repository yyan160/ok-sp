"""旅馆走门、走到东西旁边的合成房间。只用模拟时钟和替身输入，不读截图、不连游戏。

镜头位置、门标高度和字的大小、跑动、转视角、real() 里各间房的摆法取自 12-24、12-25 的录像和实机；其他摆法都是假设，只用来核对
同一套决定在挡路、门标被遮、转角和速度不准、镜头往下看、取帧慢等情况下会不会走进门，或说明原因停下。

复跑：python tests/hotel_walk_sim.py [随机房间数 [things]]，用 gains 比较各种转角比例
"""
from dataclasses import dataclass, replace
from math import atan2, cos, degrees, exp, hypot, radians, sin
from pathlib import Path
from random import Random
from statistics import median
from types import SimpleNamespace
from unittest.mock import patch
import sys

import cv2
import numpy as np

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.daily_flow import turn_rate
from src.daily_flow.camera_turn import check_run, check_view_turn
from src.daily_flow.modules import hotel_walk as hw
from src.daily_flow.modules.hotel_gate import Gate

BODY = .3                          # 角色半径（米）
BOOM, SHOULDER = 2.3, .317         # 镜头在身后多少米、往右是它的多少倍
FOCAL = 960
OPENING = 1.2                      # 门洞宽
RATE = .0062                       # 单独一次横移，每单位转多少度
START = '开战点'


@dataclass(frozen=True)
class Block:
    """挡路的东西：一条线段加厚 r 米，两端相同就是圆的。"""
    ax: float
    az: float
    bx: float
    bz: float
    r: float
    tall: bool = False             # 高到会把镜头顶近


@dataclass(frozen=True)
class Exit:
    """一扇门。face 是门朝房间里的方向（度，0 为纵深方向）；leaf 为开着的门扇在哪一侧（站在房里看，-1 左、1 右）。"""
    kind: str
    x: float
    z: float
    face: float = 180.
    leaf: int = -1


@dataclass(frozen=True)
class Thing:
    """要走到旁边的东西。body 是挡路的半径，0 为能穿过去；cone 是脸朝着它、最多偏多少度才有 F 提示。"""
    kind: str
    x: float
    z: float
    high: float                    # 标记比镜头高多少米
    reach: float                   # 离多近出现 F 提示
    body: float = 0.
    cone: float = 80.
    late: float = 0.               # 过多少秒才显出名字


@dataclass(frozen=True)
class Room:
    name: str
    exits: tuple
    blocks: tuple = ()
    signs: tuple = ()              # 会盖住门标的其他标记：(x, z, 比镜头高多少米)
    at: tuple = (0., 0.)
    yaw: float = 0.
    down: float = 0.               # 镜头往下看多少度
    high: float = 2.21             # 门标比镜头高多少米
    jump: float = float('inf')     # 玩家在第几秒碰了鼠标。之后单独一次横移放大 4.2 倍，来回小动几下才恢复
    heals: bool | None = True      # 来回小动几下能不能恢复；None 为碰运气，30 帧时就这样，没放大的也可能被弄成放大
    gain: float = 1.               # 实际转角是 RATE 的多少倍
    burst: int = 0                 # 第几次转视角被游戏放大到 4.24 倍；0 为没有
    smooth: float = .07            # 转视角慢慢转完的时间常数（秒）；0 为一下到位
    drag: float = 15.              # 横着、斜着跑过 .35 秒以后，镜头每秒跟着转多少度
    speed: float = 4.3
    ramp: float = .1               # 从起步到全速要多少秒
    glide: float = .55             # 松键后还滑多远（米）
    tap: float = .25               # 只点一下键也会跑这么多秒，连滑行约 1.2 米
    pivot: float = .25             # 掉头时先顺着原来的方向再冲这么多秒
    lag: float = .11               # 镜头跟在角色后面慢多少秒
    full: float = .15              # 认整张画面的秒数
    quick: float = .05             # 只跟一扇门时每张画面的秒数
    noise: float = .7              # 门标位置误差（像素）
    miss: float = .01              # 漏认门标的比例
    busy: bool = False             # 画面一直在变，看不出站住了
    solid: bool = True             # 墙和柱子会挡住门标
    fade: float = .1               # 碰到门口的光以后多久，房号才变成下一间
    seed: int = 0
    thing: Thing | None = None     # 有时是走到它旁边，不是走进门
    touch: float = 1.2             # 离门中间多近算碰到门口的光；人还在门外房号就变了
    page: bool = False             # 走进去马上弹出别的页面或开打，看不到房号
    device: Thing | None = None    # 下一间里开打用的东西：房号变了才有，标记与门标同名
    dim: float = 0.                # 门标离镜头多近才认得出，再远只看得到门洞；0 为都认得出
    fakes: tuple = ()              # 看着像门洞的别的东西：(x, z)


def letters(far):
    """标记离镜头 far 米时每个字多少像素：12 米以内越近越大，12 到 19 米反而越远越大，再远就按透视缩小。"""
    return 11.5+60/far if far < 12 else 400/far if far > 19 else 16.5+4.5*(far-12)/7


def nearest_on(block, x, z):
    """线段上离 (x, z) 最近的一点。"""
    dx, dz = block.bx-block.ax, block.bz-block.az
    size = dx*dx+dz*dz
    k = max(0., min(1., ((x-block.ax)*dx+(z-block.az)*dz)/size)) if size else 0.
    return block.ax+k*dx, block.az+k*dz


class World:
    """既是房间，也是 walk_through 看到的输入驱动和 see。"""

    def __init__(self, room):
        self.read = None
        self.room, self.random = room, Random(room.seed)
        self.x, self.z = self.cx, self.cz = room.at      # 角色；镜头跟着的那一点，跑起来会落在后面
        self.yaw, self.t = room.yaw, 0.
        self.v, self.swing = (0., 0.), 0.                # 速度；横着跑以后镜头还要跟着转多少度
        self.turns, self.swiped, self.count = [], -1., 0 # 还没转完的视角；上一次发出的时刻；次数
        self.touch, self.wild, self.small = room.jump, 1., 0     # 玩家什么时候碰鼠标；现在放大几倍；连着小动了几下
        self.keys, self.pressed, self.tail = (), 0., ()  # 按着的键；从什么时候起作用；刚松开、还在起作用的键
        self.back = 0.                                   # 掉头到什么时候
        self.frames, self.places = 0, []                 # 取过几张画面；每张的 (时间, 镜头位置, 朝向)
        self.shots = 0, None                             # 在同一个地方朝同一边看了几张
        self.next, self.through = None, None             # 房号从什么时候起变成下一间；人在哪扇门的另一边
        self.thing = room.thing                          # 正在找的东西
        self.facing = room.yaw                           # 角色朝哪边
        self.near = -1. if self.reached() else None      # 从什么时候起在能按 F 的地方
        self.pressed_f = False                           # F 按下去时有没有提示
        self.calls, self.path, self.violations = [], [(self.x, self.z)], 0

    # ---- 场地 ----
    def push_out(self, x, z):
        """碰到东西就沿法线退出来，因此斜着走会贴着滑行；夹在两样东西中间就停在原地。"""
        near = [b for b in self.room.blocks
                if min(b.ax, b.bx)-b.r-1 < x < max(b.ax, b.bx)+b.r+1 and min(b.az, b.bz)-b.r-1 < z < max(b.az, b.bz)+b.r+1]
        for _ in range(4):
            hit = False
            for b in near:
                px, pz = nearest_on(b, x, z)
                far, need = hypot(x-px, z-pz), b.r+BODY
                if far < need-1e-6:
                    if far < 1e-6:
                        return self.x, self.z
                    hit = True
                    x, z = px+(x-px)/far*need, pz+(z-pz)/far*need
            if not hit:
                return x, z
        return self.x, self.z

    def advance(self, seconds):
        room, end = self.room, self.t+seconds
        while self.t < end-1e-9:
            dt = min(.02, end-self.t)
            self.t += dt
            for turn in self.turns:                       # [何时开始, 还剩多少度]
                if turn[0] <= self.t:
                    part = turn[1]*(1-exp(-dt/room.smooth) if room.smooth else 1)
                    self.yaw, turn[1] = self.yaw+part, turn[1]-part
            self.turns = [turn for turn in self.turns if abs(turn[1]) > .01]
            keys = self.keys or (self.tail if self.t < self.pressed+room.tap else ())
            side, ahead = ('d' in keys)-('a' in keys), ('w' in keys)-('s' in keys)
            want, change = (0., 0.), room.speed**2/(2*room.glide)*dt
            if keys and self.t < self.back:
                r = radians(self.facing)
                want, change = (1.6*sin(r), 1.6*cos(r)), room.speed/room.ramp*dt
            elif keys and self.t > self.pressed:
                r = radians(self.yaw)+atan2(side, ahead)
                want, change = (room.speed*sin(r), room.speed*cos(r)), room.speed/room.ramp*dt
                if side and self.t-self.pressed > .35:
                    self.swing += side*room.drag*dt
            k = 1-exp(-dt/.4)
            self.yaw, self.swing = self.yaw+self.swing*k, self.swing*(1-k)
            dx, dz = want[0]-self.v[0], want[1]-self.v[1]
            k = min(1., change/(hypot(dx, dz) or 1))
            self.v = self.v[0]+dx*k, self.v[1]+dz*k
            if any(self.v):
                x, z = self.push_out(self.x+self.v[0]*dt, self.z+self.v[1]*dt)
                self.v = (x-self.x)/dt, (z-self.z)/dt
                self.x, self.z = x, z
                if hypot(*want) > 2:
                    self.facing = degrees(atan2(*want))
                self.enter()
            k = 1-exp(-dt/room.lag)
            self.cx, self.cz = self.cx+(self.x-self.cx)*k, self.cz+(self.z-self.cz)*k
            if not self.reached():
                self.near = None
            elif self.near is None:
                self.near = self.t
        self.path.append((self.x, self.z))

    def reached(self):
        thing = self.thing
        if thing is None:
            return False
        dx, dz = thing.x-self.x, thing.z-self.z
        return hypot(dx, dz) < thing.reach and abs(hw.wrap(degrees(atan2(dx, dz))-self.facing)) < thing.cone

    def enter(self):
        for e in self.room.exits:
            r = radians(e.face)
            dx, dz = self.x-e.x, self.z-e.z
            out, side = dx*sin(r)+dz*cos(r), dx*cos(r)-dz*sin(r)     # 在墙这边多少米（进了下一间为负）、偏离门中间多少米
            if self.next is None and hypot(out, side) < self.room.touch:
                self.next = self.t+self.room.fade
            if abs(out) < .6 and abs(side) < OPENING/2:
                self.through = e if out < 0 else None

    # ---- 画面 ----
    def camera(self):
        """镜头的位置和离角色多远。身后有墙时会被顶近。"""
        r = radians(self.yaw)
        dx, dz = -sin(r)+SHOULDER*cos(r), -cos(r)-SHOULDER*sin(r)
        boom = BOOM
        for step in range(1, 12):
            k = step/11*BOOM
            x, z = self.cx+dx*k, self.cz+dz*k
            if any(b.tall and hypot(x-(p := nearest_on(b, x, z))[0], z-p[1]) < b.r+.1 for b in self.room.blocks) and not self.through:
                boom = max(.3, k-BOOM/11)
                break
        return self.cx+dx*boom, self.cz+dz*boom, boom

    def project(self, x, z, up, camera):
        """房间里的一点落在画面哪里；up 是比平视时的镜头高多少米。在镜头后面时为 None。"""
        cx, cz, boom = camera
        r, p = radians(self.yaw), radians(self.room.down)
        dx, dz = x-cx, z-cz
        right, ahead = dx*cos(r)-dz*sin(r), dx*sin(r)+dz*cos(r)
        ahead, up = ahead-boom*(1-cos(p)), up-boom*sin(p)
        depth, rise = ahead*cos(p)-up*sin(p), up*cos(p)+ahead*sin(p)
        if depth < .2:
            return None
        return 960+FOCAL*right/depth, 540-FOCAL*rise/depth, depth

    def label(self, exit, camera):
        """标记在画面里的位置；在画面外、被挡住时为 None。"""
        up = exit.high if isinstance(exit, Thing) else self.room.high
        if isinstance(exit, Exit) and (camera[0]-exit.x)*sin(radians(exit.face))+(camera[1]-exit.z)*cos(radians(exit.face)) < 0:
            return None                           # 门标挂在这一侧的墙上，进了下一间就看不到了
        at = self.project(exit.x, exit.z, up, camera)
        if at is None or not (45 < at[0] < 1875 and 20 < at[1] < 900) or at[0] < 330 and 30 < at[1] < 330:
            return None
        px, py, depth = at
        body = BOOM/camera[2]
        if abs(px-650) < 85*body+20 and py > 540-226*body:
            return None                           # 被自己的头和身子盖住
        for sx, sz, up in self.room.signs:
            sign = self.project(sx, sz, up, camera)
            if sign and sign[2] < depth and abs(sign[0]-px) < 95 and abs(sign[1]-20-py) < 50:
                return None
        if self.room.solid and not self.through:  # 进了下一间，这一间的墙就不在了
            steps = max(2, int(hypot(exit.x-camera[0], exit.z-camera[1])/.3))      # 门标挂在墙面上，最后一段不算
            points = [(camera[0]+(exit.x-camera[0])*k/steps, camera[1]+(exit.z-camera[1])*k/steps) for k in range(1, steps-5)]
            if any(b.tall and any(hypot(x-(p := nearest_on(b, x, z))[0], z-p[1]) < b.r for x, z in points) for b in self.room.blocks):
                return None
        return px, py

    def openings(self, camera):
        """看得到的门洞。第二张起知道有没有东西在动，第三张起看得准。"""
        room, view = self.room, tuple(round(v, 2) for v in (*camera, self.yaw))
        self.shots = (self.shots[0]+1 if self.shots[1] == view else 1), view
        found = []
        for x, z in (*((e.x, e.z) for e in room.exits), *room.fakes):
            at = self.project(x, z, -hw.FLOOR, camera)
            if at and 40 < at[0] < 1880 and not 520 < at[0] < 800 and 2.5 < at[2] < 40:
                found.append(Gate(at[0]+self.random.gauss(0, 8), at[1]+self.random.gauss(0, 8), 1.2*FOCAL/at[2], .9))
        found.sort(key=lambda gate: -gate.y)
        return None if self.shots[0] < (3 if found else 2) else tuple(found)

    def picture(self):
        return self.yaw

    def turned(self, before, after):
        self.advance(.2)                          # 比较两张画面要这么久
        angle = hw.wrap(after-before)*self.random.gauss(1, .01)+self.random.gauss(0, .05)      # 实机画面也是这么准
        return angle if abs(angle) <= turn_rate.FURTHEST else None

    def see(self, door=None):
        room, self.frames = self.room, self.frames+1
        self.violations += door is None and bool(self.keys)      # 认整张画面要松键
        self.calls.append(('see', None if door is None else (round(door.x), round(door.y))))
        now, thing = self.t, self.thing
        counted = self.next is not None and now >= self.next
        here = not (room.page and counted and self.through)
        camera, seen = self.camera(), []
        before = next((p for p in reversed(self.places) if now-p[0] >= .12), None)       # 与 .12 秒以前的画面比
        self.places.append((now, *camera[:2], self.yaw))
        still = (not room.busy and before is not None and self.random.random() > .02
                 and hypot(camera[0]-before[1], camera[1]-before[2]) < .04 and abs(self.yaw-before[3]) < .1)
        marks = [(e, e.kind) for e in room.exits] if thing is None else [(thing, thing.kind)]
        if thing and thing.kind == START:         # 门标也是战斗标记
            marks += [(e, START) for e in room.exits if e.kind in hw.FIGHTS]
        if thing is None and room.device and counted:
            marks.append((room.device, room.exits[0].kind))
        for e, kind in marks:
            at = self.label(e, camera) if here and now >= getattr(e, 'late', 0) else None
            if at is None or self.random.random() < room.miss or door is None and at[1] < 55:
                continue
            if room.dim and thing is None and hypot(e.x-camera[0], e.z-camera[1]) > room.dim:
                continue
            size = letters(hypot(e.x-camera[0], e.z-camera[1]))*hypot(960, at[0]-960)/960
            seen.append(hw.Door(kind, at[0]+self.random.gauss(0, room.noise), at[1]+self.random.gauss(0, room.noise),
                                size*self.random.uniform(.97, 1.03)))
        if door is not None:                      # 只跟一扇门：同一种门标里离预计位置最近的
            seen = sorted((d for d in seen if door.kind in (d.kind, hw.GATE) and 0 <= door.x < 1920 and door.y >= 0),
                          key=lambda d: abs(d.x-door.x))[:1]
        gates = self.openings(camera) if room.dim and door is None and not seen else ()
        look = hw.Look(now, self.frames, here, tuple(seen), door is None, still, gates, (.5, .6, .9 if gates else 0.) if room.dim else (),
                       picture=self.yaw, fresh=self.read, next=counted and thing is None,
                       # 提示要一会儿才显出来，偶尔认不出
                       prompt=self.near is not None and now-self.near > .15 and self.random.random() > .1)
        self.advance((room.full if door is None else room.quick)*self.random.uniform(.8, 1.3)+.15*look.prompt)   # 有提示时还要认字
        return look

    # ---- 输入 ----
    def view_turn(self, units, guard):
        check_view_turn(units, (1920, 1080))
        guard()
        gap, tiny = self.t-self.swiped, abs(units) <= 2
        self.violations += not tiny and not self.small and gap < .05-1e-9           # 隔得太近会被游戏放大
        self.calls.append(('turn', units))
        if self.t >= self.touch:
            self.touch, self.wild = float('inf'), 4.2
        self.small = (self.small+1 if .016 < gap < .06 else 1) if tiny else 0
        if self.small == 6 and self.room.heals is not False:
            self.wild = 4.2 if self.room.heals is None and self.random.random() < .5 else 1.
        self.count += not tiny
        angle = units*RATE*self.room.gain*self.wild*(4.24 if self.count == self.room.burst and not tiny else 1)
        self.swiped = self.t
        self.turns.append([self.t+self.random.uniform(.02, .05), angle])
        self.advance(.003)

    def run(self, keys, seconds, guard, release_when):
        check_run(keys, seconds, release_when)
        self.violations += bool(self.keys)
        guard()
        self.calls.append((''.join(keys), seconds))
        self.advance(.02)                         # 驱动核对窗口和按键状态的时间
        way = self.yaw+degrees(atan2(('d' in keys)-('a' in keys), ('w' in keys)-('s' in keys)))
        self.back = self.t+.06+self.room.pivot if abs(hw.wrap(way-self.facing)) > 120 else 0.
        self.keys, self.pressed = keys, max(self.t+.06, self.back)
        end = self.t+seconds
        try:
            while self.t < end and not release_when():
                self.advance(.005)
        finally:
            self.keys, self.tail = (), keys


def press(world, kind, walker=None, note=None, seconds=25.):
    """旅馆流程的用法：走到以后马上按 F，约 .1 秒才到游戏里。那时提示已经没了，就从原地再走，最多三次。"""
    for _ in range(3):
        end = hw.walk_to(world, world.see, lambda: None, kind, walker, note, world.advance, seconds)
        if end.action != hw.ARRIVED:
            break
        world.advance(world.random.uniform(.06, .12))
        world.pressed_f = world.reached()
        if world.pressed_f:
            break
        world.advance(1.)
        walker = None
    return end


def run(room, walker=None, limit=25., rate=None):
    """给 rate 时模拟画面核对，几间房可共用。原来的寻路用例只给门标，按已知的 RATE 起步。"""
    world = World(room)
    if rate is None:
        rate = turn_rate.TurnRate()
        rate.learn(1, RATE)
    else:
        world.read = world.picture
    with patch.object(turn_rate, 'TURN', rate), patch.object(turn_rate, 'turned', world.turned):
        return _run(world, walker, limit)


def _run(world, walker, limit):
    room, notes, seconds = world.room, [], 0.
    walker = walker or (hw.ThingWalker(room.thing.kind, limit) if room.thing else hw.DoorWalker())
    note = lambda text: notes.append((round(world.t, 1), text))
    if room.thing:
        end, passed = press(world, room.thing.kind, walker, note, limit), world.pressed_f
    else:
        end = hw.walk_through(world, world.see, lambda: None, walker, note, world.advance)
        while end.action == hw.GONE and not world.through:       # 和旅馆流程一样：还是原来的房号就接着走
            world.advance(.3)
            end = hw.walk_through(world, world.see, lambda: None, walker, note, world.advance)
        seconds = world.t
        world.advance(1.)                         # 松键以后还会滑一段；停下时得在门的另一边
        passed = end.action in (hw.PASSED, hw.GONE) and world.through is not None
    return SimpleNamespace(room=room, passed=passed, reason=end.reason, seconds=round(seconds or world.t, 1),
                           through=world.through, notes=notes, calls=world.calls, path=world.path, walker=walker,
                           violations=world.violations)


# ---- 房间 ----
def wall(ax, az, bx, bz):
    return Block(ax, az, bx, bz, .1, True)


def table(x, z, r=.75):
    return Block(x, z, x, z, r)


def person(x, z):
    return Block(x, z, x, z, .43)


def pillar(x, z, r=.35):
    return Block(x, z, x, z, r, True)


def wing(door, side):
    """站在房里面朝门，左扇为 -1，右扇为 1。"""
    r = radians(door.face)
    hinge = -side*(OPENING/2+.05)
    x, z = door.x+cos(r)*hinge, door.z-sin(r)*hinge
    lean = r-radians(10)*side
    return Block(x, z, x+sin(lean)*OPENING*.9, z+cos(lean)*OPENING*.9, .04)


def closed(left, near, right, far, exits=()):
    """四面墙，门洞处断开，每扇门带一扇开着的门。"""
    blocks = []
    for (ax, az), (bx, bz) in zip(((left, near), (left, far), (right, far), (right, near)),
                                  ((left, far), (right, far), (right, near), (left, near))):
        size = hypot(bx-ax, bz-az)
        ux, uz = (bx-ax)/size, (bz-az)/size
        gaps = sorted((e.x-ax)*ux+(e.z-az)*uz for e in exits
                      if abs((e.x-ax)*uz-(e.z-az)*ux) < .05 and 0 < (e.x-ax)*ux+(e.z-az)*uz < size)
        start = 0.
        for gap in (*gaps, None):
            stop = size if gap is None else gap-OPENING/2-.1
            blocks.append(wall(ax+ux*start, az+uz*start, ax+ux*stop, az+uz*stop))
            start = 0. if gap is None else gap+OPENING/2+.1
    for e in exits:
        if e.leaf:
            blocks.append(wing(e, e.leaf))
    return tuple(blocks)


def exit_far(x, z, kind='战斗门', leaf=-1):
    return Exit(kind, x, z, 180., leaf)


def real(number, name='', at=None, yaw=0., down=0., **more):
    """12-24 录像里量出的各间房。门在正前方，at 是起点：在主要那扇门右边、门前各多少米。"""
    x, far = at or {1: (.3, 23), 2: (0, 21), 3: (-.3, 25.6), 4: (0, 12.4), 5: (0, 25), 6: (0, 15)}[number]
    left, right, signs = -13, 13, ()
    more.setdefault('high', {1: 1.85, 2: 2.1, 5: 1.35, 6: 2.1}.get(number, 2.21))
    if number == 1:                               # 门在 3.7 米深的凹处里
        exits, blocks = (exit_far(0, far),), (wall(-3.9, far-3.7, -3.9, far), wall(3.7, far-3.7, 3.7, far))
    elif number in (2, 6):                        # 右边 10.5 米还有一扇事件门；贴墙一排柱子
        exits, right = (exit_far(0, far, leaf=0), exit_far(10.5, far, '事件门', 0)), 16
        blocks = tuple(pillar(c, far-.6, .4) for c in (-8.75, -5.25, -1.75, 1.75, 5.25, 8.75, 12.25))
        signs = (5.2, far, 1.6),
    elif number == 3:
        exits, blocks = (exit_far(0, far, '补给门'),), (table(3.7, far-.7, .4), wall(-7, 3, -7, far-2), wall(7, 3, 7, far-2))
    elif number == 4:                             # 圆桌挡在正中，商人在它左边、能穿过去；两边是长桌和椅子，门边一对花瓶
        exits, left, right = (exit_far(0, far, '精英门'),), -7.4, 7.4
        blocks = (table(-.1, far-9.1, .93),
                  *(pillar(c, far-.3, .2) for c in (-1.4, 1.4)), *(Block(c, far-9.7, c, far-4.4, 1.1) for c in (4.4, -4.8)))
        signs = (-.1, far-9.1, .33), (-1.3, far-8.85, .8)
    else:                                         # 两扇没有门扇的门，门标低；右边那扇前面有领奖的箱子
        exits = exit_far(0, far, leaf=0), exit_far(-5.5, far, '精英门', 0)
        blocks, signs = (table(-.8, far-4.1, .4),), ((-.8, far-4.1, .3),)
    return Room(f'第 {number} 间{name}', exits, (*closed(left, -2, right, far, exits), *blocks), signs, (x, 0.), yaw, down, **more)


def hall(name, *blocks, door=None, width=7., **more):
    """空房间：门在正前方 10 米，身后一米半是墙。"""
    door = door or exit_far(0, 10)
    return Room(name, (door,), (*closed(-width, -1.5, width, 10, (door,)), *blocks), **more)


def double_doors():
    """两扇门都开进房里。录像里隔着柱子仍看得见门标，贴着门扇外侧时房号没变。"""
    door = exit_far(0, 10)
    blocks = (*closed(-24, -14, 24, 10, (door,)), wing(door, 1))
    room = Room('双开门', (door,), blocks, solid=False, touch=.7)
    for far in range(4, 21, 4):
        yield replace(room, name=f'正面 {far} 米', at=(0, 10-far))
    for far in range(4, 21, 4):
        for gap in (.8, 1.5):
            for side in (-1, 1):
                x = side*far
                yield replace(room, name=f'沿墙从 {x} 米处来，离墙 {gap} 米', at=(x, 10-gap), yaw=-90*side)
    # 12-25 第 2 间（4K）和第 6 间（2K）。按门标、墙面和来路估的起点和朝向。
    for number, at, yaw, down in ((2, (8.2, 5.), 126, 5), (6, (12.3, 9.3), 94, 8)):
        room = real(number, at=at, yaw=yaw, down=down, quick=.036, full=.08, solid=False, touch=.7)
        yield replace(room, blocks=(*room.blocks, wing(room.exits[0], -1), wing(room.exits[0], 1)))


def mirror(room):
    """左右对调的同一间房。"""
    return replace(room, name=f'{room.name}（左右对调）', at=(-room.at[0], room.at[1]), yaw=-room.yaw,
                   exits=tuple(replace(e, x=-e.x, face=-e.face, leaf=-e.leaf) for e in room.exits),
                   blocks=tuple(replace(b, ax=-b.ax, bx=-b.bx) for b in room.blocks),
                   signs=tuple((-x, z, high) for x, z, high in room.signs), thing=room.thing and replace(room.thing, x=-room.thing.x))


def with_thing(kind, x, z, size=8, late=0., **more):
    """空房间里放一样东西，她在 (0, 0)，四面墙都在 size 米以外。高低和多近有提示取自截图和实机。"""
    high, reach, body = {'住宿激励': (.84, 1.4, 0.), '退房离店': (2.1, 1.6, .2), '补给商店': (.8, 1.4, 0.), '恢复生命值': (.33, 2.3, .93)}[kind]
    door = exit_far(0, size+2),
    return Room(f'{kind}在右 {x} 前 {z} 米', door, (*closed(-size, -size, size, size+2, door), *((table(x, z, body),) if body else ())),
                thing=Thing(kind, x, z, high, reach, body, late=late), **more)


def beyond(room, far=3.5, side=0., body=0.):
    """下一间里开打用的东西，在第一扇门正后方 far 米。多近有提示取自截图：两米还有。"""
    e, r = room.exits[0], radians(room.exits[0].face)
    x, z = e.x-far*sin(r)-side*cos(r), e.z-far*cos(r)+side*sin(r)
    return replace(room, device=Thing(START, x, z, 1.5, 1.9, body), blocks=(*room.blocks, *((table(x, z, body),) if body else ())))


def cases():
    """平常会遇到的房间在前，少见的在后。"""
    return [
        real(1), real(1, '打完朝着侧墙', (0, 19), 60, 5), real(1, '打完背对着门', (0, 19), 170, 5),
        real(2, '打完朝左看', (0, 21), -45, 5), real(2, '打完在另一侧', (10, 26), 100, 5),
        real(3), real(3, '打完站在左边', (-2, 13), -30, 5),
        real(4), real(4, '进门时朝右看', yaw=27), real(4, '从左边绕', (-1.2, 12.4)),
        real(5, down=8), real(5, '朝着侧墙', (3, 25), -80, 8),
        hall('第 7 间门扇挡着，斜着走来', table(1.55, 9.3, .4), width=12., at=(-6.9, 2.8), yaw=20),      # 门框右边有木桶
        hall('第 11 间门扇挡在路上', door=exit_far(0, 10, '首领门'), width=12., at=(-7.7, .8), yaw=65),
        real(6), real(6, '战斗门在自己头后面', (4.7, 21), -1), real(6, '打完背对着门', (3, 15), -160, 5),
        hall('空房间直走'),
        *(hall(f'门在{"右" if x > 0 else "左"}边 {abs(x)} 米', door=exit_far(x, 10)) for x in (-5, -2.5, 2.5, 5)),
        hall('正前方一张圆桌', table(0, 5)), hall('正前方一张大圆桌', table(.3, 5, 1.4)), hall('正前方站着人', person(.1, 5)),
    ]


def reachable(room):
    """每扇门能不能走到：只看有没有一条留得下角色和 .12 米余量的路。"""
    near, far = room.exits[0], .2
    xs = np.arange(min(min(b.ax, b.bx) for b in room.blocks), max(max(b.ax, b.bx) for b in room.blocks), far)
    zs = np.arange(min(min(b.az, b.bz) for b in room.blocks), max(max(b.az, b.bz) for b in room.blocks), far)
    x, z = np.meshgrid(xs, zs)
    free = np.ones(x.shape, bool)
    for b in room.blocks:
        dx, dz = b.bx-b.ax, b.bz-b.az
        k = np.clip(((x-b.ax)*dx+(z-b.az)*dz)/((dx*dx+dz*dz) or 1), 0, 1)
        free &= np.hypot(x-b.ax-k*dx, z-b.az-k*dz) > b.r+BODY+.12
    _, areas = cv2.connectedComponents(free.astype('uint8'), connectivity=4)

    def area(px, pz):
        i, j = round((pz-zs[0])/far), round((px-xs[0])/far)
        return areas[i, j] if 0 <= i < len(zs) and 0 <= j < len(xs) else 0
    start = area(*room.at)
    return [start and area(e.x+sin(radians(e.face))*.6, e.z+cos(radians(e.face))*.6) == start for e in room.exits]


def random_room(seed):
    """随机一间走得通的房间：大小、门、挡路的东西、起点、镜头俯角和各种误差都随机。"""
    rnd = Random(seed)
    while True:
        wide, deep, back = rnd.uniform(4, 12), rnd.uniform(9, 26), rnd.uniform(.8, 3)
        fought = rnd.random() < .4                # 打完一场再选门：站在哪里、朝哪边都不一定
        at = (rnd.uniform(-wide+.7, wide-.7), rnd.uniform(-back+.7, deep-.7)) if fought else (rnd.uniform(-1, 1), 0.)
        exits = []
        for n in range(rnd.choice((1, 1, 2, 3))):
            kind, leaf = rnd.choice(hw.KINDS), rnd.choice((-1, -1, 0, 1))
            place = rnd.random()
            e = (Exit(kind, rnd.uniform(-wide+1.2, wide-1.2), deep, 180, leaf) if place < .7 or not n and place < .8 else
                 Exit(kind, -wide, rnd.uniform(1.5, deep-1.2), 90, leaf) if place < .85 else
                 Exit(kind, wide, rnd.uniform(1.5, deep-1.2), -90, leaf))
            if all(hypot(e.x-o.x, e.z-o.z) > 3 for o in exits):
                exits.append(e)
        blocks, signs = [], []
        for _ in range(rnd.randint(0, 7)):
            x, z, shape = rnd.uniform(-wide+.5, wide-.5), rnd.uniform(1.2, deep-1.5), rnd.random()
            if shape < .35:
                block = table(x, z, rnd.uniform(.4, 1.2))
            elif shape < .55:
                block = person(x, z)
            elif shape < .75:
                block = pillar(x, z, rnd.uniform(.25, .6))
            elif shape < .9:
                long, across = rnd.uniform(1, 3), rnd.random() < .5
                block = Block(x-long*across, z-long*(not across), x+long*across, z+long*(not across), rnd.uniform(.4, .7))
            else:
                side = rnd.choice((-1, 1))        # 从侧墙伸出来的一段墙
                block = wall(side*wide, z, side*(wide-rnd.uniform(.3, 1.2)*wide), z)
            clear = [(at, .6)]+[((e.x+sin(radians(e.face))*1.5, e.z+cos(radians(e.face))*1.5), 1.2) for e in exits]
            if all(hypot(px-(p := nearest_on(block, px, pz))[0], pz-p[1]) > block.r+BODY+keep for (px, pz), keep in clear):
                blocks.append(block)
                if .35 <= shape < .55:            # 人头上有名字
                    signs.append((x, z, rnd.uniform(.4, .8)))
        room = Room(f'随机 {seed}', tuple(exits), (*closed(-wide, -back, wide, deep, exits), *blocks), tuple(signs), at,
                    rnd.uniform(-180, 180) if fought else rnd.uniform(-1, 1),
                    down=rnd.choice((5, 5, 8, 0)) if fought else rnd.uniform(0, 1.2),
                    gain=rnd.uniform(.97, 1.03), burst=rnd.choice((0,)*9+(rnd.randint(1, 4),)), smooth=rnd.choice((0, .07, .1)), drag=rnd.uniform(5, 18),
                    high=rnd.choice((2.21, 2.21, 1.85, 1.35)),
                    speed=rnd.uniform(4.1, 4.5), ramp=rnd.uniform(.05, .2), glide=rnd.uniform(.4, .75), lag=rnd.uniform(.08, .14),
                    tap=rnd.uniform(.15, .35), pivot=rnd.uniform(.1, .3), full=rnd.uniform(.12, .4), quick=rnd.uniform(.04, .1), noise=rnd.uniform(.3, 2), miss=rnd.uniform(0, .05),
                    fade=rnd.uniform(0, .25), seed=seed, touch=rnd.uniform(.5, 1.3))
        if all(reachable(room)):
            return room


def thing_room(seed):
    """随机一间房里放一样要走到旁边的东西。高低、多近有提示取自截图和实机：宝箱和商人能穿过去。"""
    rnd = Random(seed)
    room = random_room(seed)
    walls = [b for b in room.blocks if b.tall]
    right, far = max(b.ax for b in walls), max(b.az for b in walls)
    while True:
        kind = rnd.choice(('住宿激励', '退房离店', '补给商店', '恢复生命值'))
        x, z = rnd.uniform(-right+1, right-1), rnd.uniform(1, far-1)
        back = degrees(atan2(room.at[0]-x, room.at[1]-z))
        near = rnd.uniform(1.3, 1.6)
        thing = {'住宿激励': Thing(kind, x, z, .84, near), '退房离店': Thing(kind, x, z, 2.1, near+.2, .2),
                 '补给商店': Thing(kind, x, z, .8, near), '恢复生命值': Thing(kind, x, z, .33, near+.85, .93)}[kind]
        r = radians(back)
        gap = max(thing.body+.45, .6)
        inside = Exit(kind, x+sin(r)*(gap-.6), z+cos(r)*(gap-.6), degrees(r))         # 面前站得下、走得到
        if hypot(x-room.at[0], z-room.at[1]) < thing.body+1.5 or any(
                hypot(x-(p := nearest_on(b, x, z))[0], z-p[1]) < b.r+thing.body+.9 for b in room.blocks):
            continue
        blocks = room.blocks+((table(x, z, thing.body),) if thing.body else ())
        if reachable(replace(room, exits=(inside,), blocks=blocks))[0]:
            return replace(room, thing=thing, blocks=blocks, name=f'{kind} {seed}')


def gains():
    """每档从头量一次，之后各间接着用。突变按正常走完各间所需时间的一半算。"""
    rooms = cases()
    for gain in (1, .2, .4, 2, 4.2, 8.4):
        rate = turn_rate.TurnRate()
        results = [run(replace(room, gain=gain), rate=rate) for room in rooms]
        if gain == 1:
            halfway = [r.seconds/2 for r in results]
        yield gain, results

    def jump(room, t, known=True, **more):
        rate = turn_rate.TurnRate()
        if known:
            rate.learn(1, RATE)
        return run(replace(room, jump=t, **more), rate=rate)

    yield '开始前碰过鼠标', [jump(room, 0, known=False) for room in rooms]
    yield '走到一半碰鼠标', [jump(room, t) for room, t in zip(rooms, halfway)]
    yield '开始前碰过，恢复不了', [jump(room, 0, known=False, heals=False) for room in rooms]
    yield '走到一半碰，恢复不了', [jump(room, t, heals=False) for room, t in zip(rooms, halfway)]


def main():
    if sys.argv[1:] == ['gains']:
        for gain, results in gains():
            good = [r.seconds for r in results if r.passed]
            print(gain, len(good), len(results), median(good), sum(r.violations for r in results))
            for r in results:
                if not r.passed:
                    print(r.room.name, r.reason)
        return
    if len(sys.argv) > 1:
        return survey(int(sys.argv[1]), thing_room if sys.argv[2:] else random_room)
    for room in cases():
        r = run(room)
        print(room.name, r.passed, r.seconds, r.reason, r.violations, r.notes)


def survey(count, make=random_room):
    """跑一批随机房间，报走通的比例和用时，列出每一间没走通的。"""
    results = [run(make(seed)) for seed in range(count)]
    good = sorted(r.seconds for r in results if r.passed)
    for r in results:
        if not r.passed or r.violations:
            print(r.room.name, r.seconds, r.reason, r.violations)
    print(f'{len(good)}/{count} 走通，平均 {sum(good)/len(good):.1f} 秒，一半在 {good[len(good)//2]} 秒内，'
          f'95% 在 {good[int(len(good)*.95)]} 秒内，最长 {good[-1]} 秒')


if __name__ == '__main__':
    main()
