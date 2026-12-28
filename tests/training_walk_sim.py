"""复用标记寻路的合成场地，跑历练战后到 F 的实际流程。步速、取帧耗时、提示半径均为假设。"""
from math import cos, hypot, radians, sin
from types import SimpleNamespace as NS
from unittest.mock import patch

from src.daily_flow import turn_rate
from src.daily_flow.camera_turn import check_view_turn, training_units
from src.daily_flow.modules import training_run as tr
from tests.marker_walk_sim import Case, World
from tests.training_approach_sim import Handoff


class RewardWorld(World):
    def __init__(self, angle, width, walls=(), lag=.25):
        super().__init__(Case('历练', (0., 15.), yaw=-angle, walls=walls, lag=lag, tip=2., ramp=.04, glide=.6))
        self.size = width, width*9//16
        self.rate = turn_rate.START
        self.checks = 0
        self.started = None
        self.notes = []
        self.reason = ''

    def measure(self, guard):
        guard()
        self.checks += 1
        self.advance(2*turn_rate.SETTLE+2*self.c.lag)
        return turn_rate.TURN.learn(1000, self.rate*1000)

    def marker(self):
        if self.distance() <= self.c.tip:
            return tr.Scene('reward_prompt')
        # 宝箱标记悬在空中。假设镜头俯角 6 度、标记比镜头高 1.8 米，画外沿椭圆指向目标。
        yaw, pitch, d = radians(self.bearing()), radians(6), self.distance()
        dx, ahead = d*sin(yaw)-self.c.side, d*cos(yaw)+turn_rate.BOOM
        dy = -(ahead*sin(pitch)+1.8*cos(pitch))
        depth = ahead*cos(pitch)-1.8*sin(pitch)
        radius = hypot(dx/701, dy/324)
        edge = depth <= 0 or radius*975 > depth
        if edge:
            x, y = 960+dx/radius, 497+dy/radius
        else:
            x, y = 960+975*dx/depth, 540+975*dy/depth
        point = tuple(round(v*self.size[0]/1920)*1920//self.size[0] for v in (x, y))
        side = 'reward_right' if x > 960 else 'reward_left'
        if edge and abs(x-960) > 600:
            return tr.Scene(side+'_edge', reward_edge=point)
        dx = abs(x-960)
        page = 'reward_walk' if dx <= 180 else side+('_small' if dx < 340 else '_far')
        return tr.Scene(page, reward_marker=point, reward_distance=None if edge else round(d))

    def sample(self, reward):
        if reward and self.started is None:
            self.started = self.t
        view = self.marker() if reward else tr.Scene('battle')
        self.advance(self.c.lag)
        return view

    def view_turn(self, units, guard):
        guard()
        check_view_turn(units, self.size)
        self.calls.append(('微调' if self.down else '转向', units))
        self.yaw += units*self.rate

    def training_turn(self, direction, guard, *, divisor=1):
        self.view_turn(round(training_units(direction)/divisor), guard)
        return 'turned'

    def activity_keys(self, keys, seconds, guard, release_when=None):
        guard()
        if keys == ('f',):
            self.calls.append(('f', self.distance()))
            raise Handoff()
        if keys == ('w',) and not release_when:
            self.calls.append(('w', seconds))
            self.down = True
            self.advance(seconds)
            self.down = False
        else:
            super().activity_keys(keys, seconds, guard, release_when)

    def run(self, module=tr):
        task = NS(config={tr.ALLOW: True, tr.RATE: tr.SINGLE}, sleep=self.advance,
                  info_set=lambda key, msg: self.notes.append(msg))
        rate = turn_rate.TurnRate()
        with patch.object(turn_rate, 'TURN', rate), patch.object(module, 'monotonic', lambda: self.t), \
                patch.object(module.combat, 'run_combat', autospec=True, return_value=None):
            try:
                module.execute(task, self, None, NS(assert_clear=lambda: None), self.sample, lambda: None,
                               expected_energy=100, from_restart=True, measure_turn=self.measure)
            except Handoff:
                pass
            except RuntimeError as e:
                self.reason = str(e)
        self.seconds = self.t-self.started
        self.learned = rate.value
        self.metres = sum(hypot(x-u, y-v) for (x, y), (u, v) in zip(self.path, self.path[1:]))
        return self
