"""State retained for one hotel task, independent of its eventual room count."""
from dataclasses import dataclass, field

from src.daily_flow.modules.hotel_catalog import exact_item


@dataclass
class HotelRound:
    """一局的完成情况。每个宝箱房的胜利和领奖分开记，退出结算也确认后才算完成一轮。"""
    won: set = field(default_factory=set)        # 战后回到选门提示或通关结算的宝箱房
    claimed: dict = field(default_factory=dict)  # 房号 → 已核验扣掉的精力
    skipped: set = field(default_factory=set)    # 没开领奖，或确认房里没有宝箱，或接手时末房已经打完
    short: str = ''                              # 精力不够、放弃了宝箱的说明；这一局不算按设置完成
    left: bool = False                           # 退出结算后已回到旅馆页面或大世界
    collect_free: bool = False
    between_rounds: bool = False
    perks_failed: bool = False  # 加点没认准，本次启动的后几轮也跳过

    @property
    def complete(self):
        return self.left and bool(self.won) and all(
            room in self.claimed or room in self.skipped for room in self.won)


class HotelProgress:
    def __init__(self):
        self.room = None
        self.candidate = None
        self.conflict = False
        self.door_walked = False
        self.passed = False   # 看着走过了门，下一间的房号还没核对
        self.next_seen = False   # 走门时已经读到过一次下一间的房号
        self.provisional = False
        self.sent = set()
        self.buff_groups = {}
        self.pending_card = None
        self.pending_names = None
        self.pending_choice = None

    def new_buff_group(self, kind, names, left=False):
        """换了两张以上就是新一组。只换一张时，要 left（选牌页中间消失过），六张牌也都要认得。"""
        old_groups = self.buff_groups.get(kind, ())
        return bool(names and old_groups and all(self._other_group(kind, set(names), set(old or ()), left)
                                                 for old in old_groups))

    @staticmethod
    def _other_group(kind, current, previous, left):
        added = current - previous
        if len(added) != 1:
            return bool(previous) and len(added) >= 2
        if not left or len(current) != 3 or len(previous) != 3:
            return False
        before, = previous - current
        after, = added
        # 绿铜矿和斑铜矿只差一个字，不能排除误读。
        return (all(exact_item(kind, name) for name in current | previous)
                and not (len(before) == len(after) and sum(a != b for a, b in zip(before, after)) == 1))

    def _reset_actions(self):
        self.sent.clear()
        self.buff_groups.clear()
        self.pending_card = None
        self.pending_names = self.pending_choice = None

    @property
    def next_room(self):
        """过门后该到的房间；没看着走过门、或已是末房时为 None。"""
        if self.passed and self.room and self.room[0] < self.room[1]:
            return self.room[0] + 1, self.room[1]
        return None

    def observe(self, raw):
        """连续两次读到同一个房号才算。走门时已经读到过一次下一间的，再读到一次就算。"""
        stable = raw is not None and (raw == self.candidate or self.next_seen and raw == self.next_room)
        self.candidate = raw
        if raw is not None and raw == self.room:
            self.passed = False                # 还读得到原来的房号，其实没过去
        if raw is None or raw == self.room or not stable:
            return False
        if self.room is not None:
            current, total = self.room
            if not self.door_walked or raw != (current + 1, total):
                self.conflict = True
                return False
        return self._enter(raw)

    def enter_next(self):
        """一进门就开打时左上角没有房号：走过了门又开打，就是下一间。打完读到的房号仍会核对。"""
        room = self.next_room
        return bool(room) and not self.provisional and self._enter(room)

    def _enter(self, room):
        self.room = room
        self.door_walked = self.passed = False
        # A battle/cards started provisionally after seeing the transition
        # belong to the newly verified room, not a second copy of that room.
        if not self.provisional:
            self._reset_actions()
        self.provisional = False
        return True

    def begin_provisional(self):
        if not self.provisional:
            self.provisional = True
            self._reset_actions()
