"""采集路点相隔约一米。每次只看通往下一次拾取或空格的这一段。"""
from math import atan2, degrees, dist

from src.daily_flow.modules.marker_walk import wrap
from src.daily_flow.modules.street_routes import Route, _foot
from src.daily_flow.modules.street_way import Way


class Trail(Route):
    def __init__(self, say):
        super().__init__(None, None, say)
        self.blocked = []
        self.offset = 0

    def join(self, here):
        """被挤开后沿路往前找十五米。走回路上才改进度，避免每帧又往前跳十五米。"""
        best = self.index
        foot = _foot(self.path[best-1], self.path[best], here)
        if dist(here, foot) <= .9:
            return
        left = 15-dist(foot, self.path[best])
        for i in range(best+1, len(self.path)):
            a, b = self.path[i-1], self.path[i]
            left -= dist(a, b)
            if left < 0:
                break
            near = _foot(a, b, here)
            if dist(near, here) < dist(foot, here):
                best, foot = i, near
        if dist(here, foot) <= .9:
            self.index = best
        else:
            return foot

    def turn(self, at, blocked=False, nearby=True):
        here = self.local(at)
        goal = self.join(here)
        if goal is None:
            while dist(here, self.path[self.index]) <= .9:
                self.index += 1
                if self.index == len(self.path):
                    self.path = []
                    return None
            goal = self.path[self.index]
            # 直段多看几步。拐弯时检查所有中间点到捷径的距离，给转弯留些余量。
            for i in range(self.index+1, len(self.path)):
                step = self.path[i]
                if dist(here, step) > 4 or any(dist(p, _foot(here, step, p)) > .65 for p in self.path[self.index:i]):
                    break
                goal = step
        return wrap(degrees(atan2(goal[0]-here[0], goal[1]-here[1]))+self.axis-at[2])


class TrailWay(Way):
    def __init__(self, route):
        super().__init__()
        self.route = route

    def _slow_side(self, t, at):
        return 0        # 录的路要贴着走，撞上先试跳，不往旁边斜着绕

    def blocked(self, t, at):
        if super().blocked(t, at):
            self.route.blocked.append(self.route.offset+self.route.index)
            # 采集要贴着原路走，撞上后沿墙滑出去也要先试跳。
            self.stalled = True
            return True
        return False
