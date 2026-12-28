"""希尔伯特旅馆 · 记住本局的队伍，选牌、随机事件和商店按它打分。只看画面，不发送输入。

- 自动配队时，点人时页面上写的名字就是队伍；
- 已经配好的队伍，看登记页右下的头像决定要不要换主控，续订时不换队；
- 从房间里启动，或当时没认全的，在催化剂选择页左下补认；在那之前每进一间看一眼左下角轮盘；
- 主控一直认不出就按指定的主 C 算，没指定用灰姑娘。
"""
from dataclasses import replace

from src.daily_flow.char_catalog import zh_name
from src.daily_flow.char_recog import HOTEL_BAR_CENTERS, HOTEL_TIER_CENTERS, TeamState
from src.daily_flow.modules import hotel_roster
from src.daily_flow.modules.hotel_lineup import LEAD

MAX_LOOKS = 3  # 一局里最多认几次头像、几次轮盘
DEFAULT = TeamState(LEAD, (LEAD, None, None, None), 'default', 0., complete=False)


def _real(frame):
    return getattr(frame, 'shape', ())[:2] == (1080, 1920) and hasattr(frame, '__array_interface__')


def _known(team):
    return sum(map(bool, team.members))


class Team:
    """队伍放在 task._hotel_team。recognizer() 返回认头像用的 CharacterRecognizer。"""
    def __init__(self, task, recognizer):
        self.task, self.recognizer = task, recognizer
        self.looks = self.wheel_looks = 0
        self.fresh = False  # 刚登记、还没进第一间：这时轮盘的顺序就是队伍的顺序
        cfg = getattr(task, 'config', None) or {}
        self.chosen, self.lineup = hotel_roster.lead_setting(cfg)
        self.auto = cfg.get(hotel_roster.CFG_AUTO_ROSTER, False)
        self.warn = self.chosen and not self.lineup
        self.default = (replace(DEFAULT, active=self.chosen, members=(self.chosen, None, None, None))
                        if self.chosen else DEFAULT)
        task._hotel_team = self.default
        task._hotel_picks = None  # 自动配队的进度，见 hotel_roster.Picks

    def needs_change(self, frame):
        """登记前只核对主控，不能把准备换掉的队伍记成本局队伍。"""
        if not self.auto or not self.chosen or self.lineup or not _real(frame):
            return False
        current = self.recognizer().recognize_heads(frame, HOTEL_TIER_CENTERS, 'hotel_tier')
        return bool(current and current.active and current.active != self.chosen)

    def update(self, team):
        """没认全时，认出更多人或补认出主控才更新。"""
        if team is None:
            return
        old = self.task._hotel_team
        found_lead = self.chosen and team.active and not any(old.members[:1])
        if not team.complete and old is not self.default and not found_lead and _known(team) <= _known(old):
            return
        if self.warn and not self.auto and team.active and team.active != self.chosen:
            name = zh_name(team.active)
            self.task.log_info(f'登记的主控是{name}，和设置的主 C 不一样，这局按{name}选牌')
            self.warn = False
        if self.lineup and self.chosen:
            team = replace(team, active=self.chosen)
        elif not team.active:
            team = replace(team, active=old.active if self.chosen else LEAD, complete=False)
        if team != old:
            self.task._hotel_team = team
            names = ' / '.join(zh_name(m) for m in team.members if m) + ('' if team.complete else '，其余没认出')
            self.task.info_set('旅馆队伍', f'主控={zh_name(team.active)}（{names}）')

    def verified_lead(self):
        # 付费前须有核实的主控槽；指定/灰姑娘兜底和会随切人转动的轮盘都不是凭据。
        team = self.task._hotel_team
        return bool(team.source not in ('default', 'wheel') and team.confidence > 0
                    and team.active and team.members and team.members[0] == team.active)

    def read_tier(self, frame):
        self._read(frame, HOTEL_TIER_CENTERS, 'hotel_tier')
        lead = self.task._hotel_team.active
        if self.warn and self.auto and lead != self.chosen:
            self.task.log_info(f'没能换上{zh_name(self.chosen)}，保留原队伍，这局按{zh_name(lead)}选牌')
            self.warn = False

    def read_bar(self, frame):
        self._read(frame, HOTEL_BAR_CENTERS, 'hotel_bar')

    def _read(self, frame, centers, source):
        team = self.task._hotel_team
        # 轮盘会随切人转动，那里排第一的不一定是主控，还要在这里核对一次。
        if team.complete and team.source != 'wheel' or self.looks >= MAX_LOOKS or not _real(frame):
            return
        self.looks += 1
        self.update(self.recognizer().recognize_heads(frame, centers, source))
        if self.task._hotel_team is self.default:
            self.task.info_set('旅馆队伍', f'没认出队伍，先按{zh_name(self.default.active)}队选牌')

    def entered_room(self, frame):
        """刚进一间房；一进门就开打时 frame 给 None。

        刚登记进来的存下轮盘头像，以后从房间里启动时用；还不知道队伍的，用存过的头像认。"""
        fresh, self.fresh = self.fresh, False
        if not _real(frame):
            return
        team = self.task._hotel_team
        if team is self.default:
            if self.wheel_looks < MAX_LOOKS:
                self.wheel_looks += 1
                self.update(self.recognizer().recognize_wheel(frame))
        elif fresh:
            self.recognizer().learn_wheel_from_frame(frame, team.members)
