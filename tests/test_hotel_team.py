"""旅馆自动配队（hotel_lineup 的规则、hotel_roster.pick_step 的点击）和本局队伍（hotel_team）。"""
from itertools import count, cycle
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src.daily_flow.char_recog import (
    HOTEL_BAR_CENTERS, HOTEL_CLEAR_BUTTON, HOTEL_REGISTER_BUTTON, HOTEL_SLOT_CENTERS, HOTEL_TIER_CENTERS,
    CharacterRecognizer, TeamState)
from src.daily_flow.modules import hotel, hotel_entry, hotel_roster as roster, hotel_team
from src.daily_flow.modules.hotel_lineup import choose, person, trained_level

# 一个真实账号的角色列表，按页面顺序：名字、等级、当协战时的标签
ACCOUNT = (
    ('厄什栗', 50, ()), ('考狄莱', 20, ('破韧', '增益')), ('尔阁', 1, ('高频', '增益')), ('馨西亚二世', 30, ('低频', '增益')),
    ('汀思黎', 50, ('破韧', '增益')), ('库拉蒂', 40, ('低频', '生存')), ('雾宁', 6, ('低频', '直伤')),
    ('摩戈', 1, ('高频', '治疗')), ('古科', 1, ('低频', '增益')), ('法索', 1, ('低频', '治疗')),
)
OWN_TEAM = ['厄什栗', '汀思黎', '库拉蒂', '馨西亚二世']


def account(**levels):
    return tuple((name, levels.get(name, level), tags) for name, level, tags in ACCOUNT)


class Page:
    """会对点击有反应的「选择角色」页：点卡片上阵，再点一次取下，右边写出刚点的是谁。"""
    def __init__(self, people=ACCOUNT, *, team=(), late=0, lost=(), slips=(), close_up=False, opening=0):
        self.people = people
        names = [name for name, _, _ in people]
        self.slots = ([names.index(name) for name in team] + [None] * 4)[:4]
        self.shown = None       # 右边写的是谁：(第几张卡, 是不是主控)
        self.late = late        # 点完后，右边要过几眼才换成新的名字
        self.stale = 0
        self.before = None
        self.lost = lost        # 第几次点击没被收到，从 0 数
        self.slips = slips      # 第几次点击落到了后面那张卡上
        self.close_up = close_up  # 取下一个人后，后面的人往前补
        self.opening = opening    # 刚打开的前几眼，编队槽还在从右边滑进来
        self.count = 0
        self.clicks = []
        self.registered = False

    @staticmethod
    def corner(i):
        return roster.ROSTER_COLS[i % 4], roster.ROSTER_ROWS[i // 4]

    def frame(self):
        self.stale = max(0, self.stale - 1)
        img = np.full((1080, 1920, 3), 14, np.uint8)
        for i in range(len(self.people)):
            x, y = self.corner(i)
            img[y + 30:y + 110, x + 10:x + 100] = 90, 60, 120
            if i in self.slots:
                img[y:y + 24, x + 106:x + 132] = 250
        late, self.opening = 50 * self.opening, max(0, self.opening - 1)
        for member, (x, y) in zip(self.slots, HOTEL_SLOT_CENTERS):
            x += late
            if member is None:
                cv2.line(img, (x - 12, y), (x + 12, y), (235, 235, 235), 3)
                cv2.line(img, (x, y - 12), (x, y + 12), (235, 235, 235), 3)
            else:
                cv2.circle(img, (x, y), 34, (60, 120, 230), -1)
        if None in self.slots:
            x, y = HOTEL_SLOT_CENTERS[self.slots.index(None)]
            cv2.fillPoly(img, [np.array([[x - 9, y - 58], [x + 9, y - 58], [x, y - 48]], np.int32)], (185, 230, 245))
        if self.ready():
            for x, y, r, b in roster.REGISTER_WINGS:
                img[y:b, x:r] = 145, 205, 235
        return img

    def ready(self):
        return self.slots[0] is not None and any(member is not None for member in self.slots[1:])

    def text(self, _frame, _task, *box):
        fixed = {roster.ROSTER_HEADER_BOX: '选择角色', roster.LEAD_LABEL_BOX: '主控角色',
                 roster.REGISTER_LABEL_BOX: '登记入住', roster.ADVISED: '等级40'}
        if box in fixed:
            return fixed[box],
        for i, (_, level, _) in enumerate(self.people):
            if box == roster._at((i // 4, i % 4), roster.CARD_LEVEL):
                return f'Lv.{level}',
        shown = self.before if self.stale else self.shown
        if shown:
            (name, _, tags), leads = self.people[shown[0]], shown[1]
            if box == roster.ROLE_BOX:
                return '主控角色' if leads else '协战角色',
            if box == (roster.LEAD_NAME if leads else roster.PARTNER_NAME):
                return name,
            if box == roster.PARTNER_TAGS and not leads:
                return tags
        return ()

    def click(self, point):
        n, self.count = self.count, self.count + 1
        if n in self.lost:
            return
        if point == HOTEL_CLEAR_BUTTON:
            self.slots = [None] * 4
        elif point == HOTEL_REGISTER_BUTTON:
            self.registered = self.ready()
        else:
            i = next((i for i in range(len(self.people))
                      if all(0 < p - c < size for p, c, size in zip(point, self.corner(i), (132, 126)))), None)
            if i is None:
                return
            i = (i + (n in self.slips)) % len(self.people)
            if i not in self.slots and None not in self.slots:
                return  # 四个槽都满了，再点别的卡没有反应
            self.clicks.append(self.people[i][0])
            self.before, self.stale = self.shown, self.late + 1
            if i in self.slots:
                self.slots[self.slots.index(i)] = None
                if self.close_up:
                    self.slots = ([m for m in self.slots if m is not None] + [None] * 4)[:4]
            else:
                slot = self.slots.index(None)
                self.slots[slot] = i
                self.shown = i, slot == 0

    def team(self):
        return [self.people[i][0] for i in self.slots if i is not None]


class HeadRowTests(unittest.TestCase):
    """登记页、催化剂页和选人页排成一排的头像。认不准的必须留空，不能猜。"""
    @classmethod
    def setUpClass(cls):
        cls.recog = CharacterRecognizer()

    def row(self, centers, heads, size=68):
        img = np.full((1080, 1920, 3), 14, np.uint8)
        for (x, y), who in zip(centers, heads):
            if who is None:
                cv2.line(img, (x - 12, y), (x + 12, y), (235, 235, 235), 3)
                cv2.line(img, (x, y - 12), (x, y + 12), (235, 235, 235), 3)
                continue
            face = self.recog.avatars['gratia'][:, ::-1] if who == '?' else self.recog.avatars[who]
            half = size // 2
            img[y - half:y + half, x - half:x + half] = cv2.resize(face, (size, size), interpolation=cv2.INTER_AREA)[:, :, :3]
            cv2.circle(img, (x, y), half + 2, (240, 240, 240), 3)
        return img

    def test_names_come_in_team_order_at_every_size(self):
        team = 'cinderella', 'tinsley', 'gratia', 'cynthia-ii'
        for centers, size in ((HOTEL_TIER_CENTERS, 64), (HOTEL_BAR_CENTERS, 72), (HOTEL_SLOT_CENTERS, 56)):
            found = self.recog.recognize_heads(self.row(centers, team, size), centers, 'x')
            self.assertEqual((found.active, found.members, found.complete), ('cinderella', team, True))

    def test_empty_slots_count_as_known_and_unsure_heads_stay_open(self):
        found = self.recog.recognize_heads(self.row(HOTEL_TIER_CENTERS, ('cinderella', 'tinsley', None, None)), HOTEL_TIER_CENTERS, 'x')
        self.assertEqual((found.members, found.complete), (('cinderella', 'tinsley', None, None), True))
        found = self.recog.recognize_heads(self.row(HOTEL_TIER_CENTERS, ('?', 'tinsley', None, None)), HOTEL_TIER_CENTERS, 'x')
        self.assertEqual((found.active, found.members, found.complete), (None, (None, 'tinsley', None, None), False))

    def test_nothing_to_read(self):
        for heads in ((None,) * 4, ('?',) * 4):
            self.assertIsNone(self.recog.recognize_heads(self.row(HOTEL_TIER_CENTERS, heads), HOTEL_TIER_CENTERS, 'x'))


class PartlyKnownTeamTests(unittest.TestCase):
    def test_nobody_is_punished_for_a_partner_that_was_not_recognised(self):
        def scores(team):
            return hotel.hotel_strategy.choose_card_index('礼宾卡', ('火海流淌', '荣誉与谦卑', '黑色蜂蜜'), team).scores
        known = scores(TeamState('cinderella', ('cinderella', 'tinsley', 'firtho', 'cynthia-ii'), 'x', 1.))
        partly = scores(TeamState('cinderella', ('cinderella', 'tinsley', None, None), 'x', 1., complete=False))
        self.assertEqual(max(partly), partly[0])
        self.assertGreater(partly[1], known[1])  # 库拉蒂的专属卡：确定没有她才扣大分


class LineupRuleTests(unittest.TestCase):
    def pick(self, people, need=30):
        people = {i: person(name, level, tags) for i, (name, level, tags) in enumerate(people)}
        names = [name for name, *_ in self.last]
        return [names[i] for i in choose(people, need)]

    def names(self, **levels):
        self.last = account(**levels)[1:]
        return self.pick(self.last)

    def test_one_partner_of_each_kind(self):
        self.assertEqual(self.names(), OWN_TEAM[1:])

    def test_level_comes_before_priority(self):
        """第一优先只有 1 级或 20 级，不如第二优先的 40 级；都练过时才看优先级。"""
        for low in (1, 20):
            self.assertEqual(self.names(汀思黎=low, 考狄莱=40)[0], '考狄莱')
        self.assertEqual(self.names(汀思黎=30, 考狄莱=60)[0], '汀思黎')

    def test_nobody_trained_takes_the_highest_level_of_the_kind(self):
        self.assertEqual(self.names(库拉蒂=5, 法索=8, 摩戈=8)[1], '摩戈')

    def test_same_priority_takes_the_higher_level_then_the_higher_star(self):
        self.assertEqual(self.names(库拉蒂=1, 法索=45, 摩戈=40)[1], '法索')
        self.assertEqual(self.names(库拉蒂=1, 法索=40, 摩戈=40)[1], '摩戈')

    def test_missing_kind_is_filled_and_main_dealers_come_last(self):
        self.last = (('雾宁', 60, ('低频', '直伤')), ('汀思黎', 40, ()), ('馨西亚二世', 40, ()), ('古科', 35, ()))
        self.assertEqual(self.pick(self.last), ['汀思黎', '古科', '馨西亚二世'])
        self.last = self.last[:3]
        self.assertEqual(self.pick(self.last), ['汀思黎', '雾宁', '馨西亚二世'])

    def test_unknown_name_is_sorted_by_its_tags(self):
        self.assertEqual([person('新角色', 40, tags).kind for tags in (('高频', '治疗'), ('破韧', '增益'), ('低频', '增益'), ('直伤',))],
                         ['生存', '击破', '辅助', None])

    def test_trained_follows_the_tier_and_the_lead(self):
        self.assertEqual([trained_level(*case) for case in ((40, 50), (None, 50), (10, 50), (60, 50))], [30, 30, 30, 50])


class PickingTests(unittest.TestCase):
    def play(self, page, *, order=None, config=None, looks=200, heads='cinderella', grid=()):
        """照旅馆流程的做法：连着两眼给出同一步才点。返回每一步的名称。"""
        task = SimpleNamespace(config={roster.CFG_AUTO_ROSTER: True, **(config or {})}, ocr=Mock(), log_info=Mock())
        self.task = task
        recognizer = SimpleNamespace(
            rank_cards=lambda img, slug, corners: list(order or range(len(corners))),
            recognize_roster_grid=lambda img: grid() if callable(grid) else grid,
            recognize_heads=lambda *a: TeamState(heads, (heads, 'tinsley', None, None), 'hotel_slots', .9, False))
        steps, last = [], None
        with patch.object(roster, '_read', page.text):
            roster.start_picking(page.frame(), task)
            for _ in range(looks):
                self.decision = roster.roster_action(page.frame(), task, recognizer=recognizer)
                action, last = self.decision.action, (self.decision.action if self.decision.action != last else None)
                if action and last is None:
                    page.click(action[1])
                    steps.append(action[0].split('（')[0])
                    if page.registered:
                        break
        return steps

    def test_follow_keeps_the_original_clicks(self):
        for team, order, expected in (
            ((), None, OWN_TEAM),
            ((), [1, 0, *range(2, 10)], ['考狄莱', '考狄莱', *OWN_TEAM]),
            (OWN_TEAM, None, []),
        ):
            old, new = Page(team=team), Page(team=team)
            steps = self.play(old, order=order)
            self.assertEqual(self.play(new, order=order, config={'主 C': '跟随队伍'}), steps)
            self.assertEqual(old.clicks, expected)
            self.assertEqual(new.clicks, expected)

    def test_each_lead_takes_their_trained_partners(self):
        others = ['汀思黎', '库拉蒂', '馨西亚二世', '法索', '考狄莱', '古科', '梭闪', '劳伦', '格林', '咯噔队长', '尔阁']
        for name, partners in (
            ('灰姑娘', ['汀思黎', '库拉蒂', '馨西亚二世']),
            ('海基', ['汀思黎', '法索', '梭闪']),
            ('阿芙', ['考狄莱', '法索', '古科']),
            ('雷可司', ['劳伦', '法索', '格林']),
            ('边沁', ['咯噔队长', '法索', '尔阁']),
        ):
            with self.subTest(name=name):
                page = Page([(n, 40 if n in partners else 50, ()) for n in [*others[:1], name, *others[1:]]])
                self.play(page, config={'主 C': '侦探' if name == '海基' else name})
                self.assertTrue(page.registered)
                self.assertEqual(page.team()[0], name)
                self.assertCountEqual(page.team()[1:], partners)

    def test_training_first_and_other_dealers_only_as_a_last_resort(self):
        page = Page([('阿芙', 50, ()), ('考狄莱', 1, ()), ('汀思黎', 40, ()), ('古科', 40, ()), ('法索', 40, ())])
        self.play(page, config={'主 C': '阿芙'})
        self.assertCountEqual(page.team(), ['阿芙', '汀思黎', '古科', '法索'])
        page = Page([('雾宁', 50, ()), ('灰姑娘', 60, ()), ('阿芙', 60, ()), ('库拉蒂', 1, ()),
                     ('汀思黎', 40, ()), ('法索', 40, ())])
        self.play(page, config={'主 C': '侦探'})
        self.assertCountEqual(page.team(), ['雾宁', '库拉蒂', '汀思黎', '法索'])

    def test_rebuild_only_if_both_leads_were_identified(self):
        card = SimpleNamespace(row=1, col=2, slug='detective-muninn', margin=.3)
        for heads, grid in ((None, [card]), ('detective-muninn', [card]), ('cinderella', [])):
            page = Page(team=OWN_TEAM)
            self.assertEqual(self.play(page, config={'主 C': '侦探'}, heads=heads, grid=grid), ['选人登记入住'])
            self.assertEqual(page.team(), OWN_TEAM)
            if not grid:
                self.task.log_info.assert_called_once()
                self.assertIn('侦探', self.task.log_info.call_args.args[0])
            else:
                self.task.log_info.assert_not_called()
        page = Page(team=OWN_TEAM)
        steps = self.play(page, config={'主 C': '侦探'}, grid=[card])
        self.assertEqual((steps[0], steps[-1]), ('清空编队', '选人登记入住'))
        self.assertEqual(page.team()[0], '雾宁')
        self.assertEqual(self.decision.team.active, 'detective-muninn')

    def test_do_not_clear_on_a_conflicting_or_moving_card(self):
        first = SimpleNamespace(row=1, col=2, slug='detective-muninn', margin=.3)
        second = SimpleNamespace(row=1, col=3, slug='detective-muninn', margin=.3)
        tied = SimpleNamespace(row=1, col=2, slug='detective-muninn', margin=0)
        for grid in ([tied], cycle(([first], [second])).__next__):
            page = Page(team=OWN_TEAM)
            steps = self.play(page, config={'主 C': '侦探'}, grid=grid, looks=10)
            self.assertNotIn('清空编队', steps)
            self.assertEqual(page.team(), OWN_TEAM)

    def test_unreadable_levels_keep_the_configured_team(self):
        page = Page(team=OWN_TEAM)
        read = page.text
        page.text = lambda *args: tuple(w for w in read(*args) if not w.startswith('Lv.'))
        self.assertEqual(self.play(page, config={'主 C': '侦探'}), ['选人登记入住'])
        self.task.log_info.assert_called_once()

    def test_picks_the_expected_team_with_one_click_each(self):
        page = Page()
        steps = self.play(page)
        self.assertEqual(page.clicks, OWN_TEAM)
        self.assertEqual(steps, ['上阵1号位', '上阵2号位', '上阵3号位', '上阵4号位', '选人登记入住'])
        self.assertEqual((self.decision.team.members, self.decision.team.source, self.decision.team.complete),
                         (('cinderella', 'tinsley', 'gratia', 'cynthia-ii'), 'names', True))

    def test_card_that_only_looks_like_her_is_taken_down(self):
        page = Page()
        steps = self.play(page, order=[1, 0, *range(2, 10)])
        self.assertEqual(steps[:3], ['上阵1号位', '撤下1号位', '上阵1号位'])
        self.assertEqual((page.clicks[:3], page.team()), (['考狄莱', '考狄莱', '厄什栗'], OWN_TEAM))

    def test_late_name_and_lost_click_do_not_mix_people_up(self):
        for page in (Page(late=4), Page(lost=(0,)), Page(lost=(0, 1), late=2)):
            self.play(page)
            self.assertTrue(page.registered)
            self.assertEqual((page.clicks, page.team()), (OWN_TEAM, OWN_TEAM))

    def test_untrained_first_choice_is_replaced_whether_or_not_slots_close_up(self):
        for close_up in (False, True):
            page = Page(account(汀思黎=20, 考狄莱=40, 古科=45), close_up=close_up)
            self.play(page)
            self.assertTrue(page.registered)
            self.assertCountEqual(page.team(), ['厄什栗', '考狄莱', '库拉蒂', '馨西亚二世'])
            slugs = [roster.resolve_character(name).slug for name in page.team()]
            self.assertEqual(list(self.decision.team.members), slugs)  # 顺序也要对，轮盘头像按它存

    def test_without_her_the_lead_is_chosen_as_before(self):
        page = Page(account()[1:])
        steps = self.play(page)
        self.assertTrue(page.registered)
        self.assertEqual(len(page.team()), 4)
        self.assertNotIn(None, self.decision.team.members)
        self.assertEqual(steps[-1], '选人登记入住')

    def test_team_made_by_the_player_is_kept(self):
        page = Page(team=('厄什栗', '考狄莱', '尔阁', '雾宁'))
        self.assertEqual(self.play(page), ['选人登记入住'])
        self.assertEqual(page.clicks, [])

    def test_slots_still_sliding_in_are_not_taken_for_a_team(self):
        for team, steps in (((), 5), (('厄什栗', '考狄莱', '尔阁', '雾宁'), 1)):
            page = Page(team=team, opening=3)
            seen = []
            with patch.object(roster, 'pick_step', side_effect=lambda *a, _real=roster.pick_step, **k: seen.append(_real(*a, **k)) or seen[-1]):
                self.assertEqual(len(self.play(page)), steps)
            self.assertNotIn('clear_slots', [decision.status for decision in seen])
            self.assertEqual(page.team(), list(team) or OWN_TEAM)

    def test_half_a_team_is_cleared_first(self):
        page = Page(team=('考狄莱', '尔阁'))
        self.assertEqual(self.play(page)[0], '清空编队')
        self.assertEqual(page.team(), OWN_TEAM)

    def test_small_account_registers_with_fewer_people(self):
        page = Page(ACCOUNT[:2])
        self.play(page)
        self.assertEqual((page.registered, page.team()), (True, ['厄什栗', '考狄莱']))

    def test_stops_before_registering_when_told_to(self):
        page = Page()
        self.play(page, config={roster.CFG_AUTO_REGISTER: False}, looks=60)
        self.assertEqual((page.registered, page.team(), self.decision.status), (False, OWN_TEAM, 'ready'))

    def test_named_team_that_is_never_recognised_ends_too(self):
        """填了「旅馆目标阵容」、上阵的头像又总被认成别人时，会清空重选个没完。"""
        task = SimpleNamespace(config={roster.CFG_AUTO_ROSTER: True, roster.CFG_LINEUP: '厄什栗,汀思黎'})
        steps = cycle((roster.RosterDecision(True, 'select_card', ('上阵1号位厄什栗', (90, 180))),
                       roster.RosterDecision(True, 'clear_slots', ('清空编队', HOTEL_CLEAR_BUTTON))))
        with (patch.object(roster, 'plan_roster_step', side_effect=lambda *a, **k: next(steps)),
              patch.object(roster, 'monotonic', side_effect=count().__next__)):
            seen = [roster.roster_action(None, task, recognizer=Mock()) for _ in range(22)]
        self.assertEqual([decision.status for decision in seen[-2:]], ['select_card', 'unavailable'])
        self.assertIn('选人页 20 秒没有进展，停在「清空编队」', seen[-1].reason)


class FlowTests(unittest.TestCase):
    def run_flow(self, page, config, *, lag=0., after=lambda page, where: None, registered=None, edit='配置阵容', lose_card=False,
                 button=None):
        """从登记页开始：没配队 → 选人页 → 登记 → 进第一间。

        lag 是点击多少秒后页面才有反应；after 在选人页每次点击后调用，用来让页面自己变样。"""
        now, where, clicks, waiting = [0.], ['tier'], [], []

        def look():
            now[0] += .1
            self.assertLess(now[0], 400, '一直没有停下来')
            while waiting and waiting[0][0] <= now[0]:
                react(waiting.pop(0)[1])
            return page.frame() if where[0] == 'roster' else np.zeros((1080, 1920, 3), np.uint8)

        def react(point):
            if where[0] == 'tier':
                n, page.count = page.count, page.count + 1
                if n not in page.lost:
                    where[0] = 'room' if registered and point == (1518, 988) else 'roster'
            elif where[0] == 'roster':
                page.click(point)
                if page.registered:
                    where[0] = 'room'
                after(page, where)
        window = SimpleNamespace(hwnd=21)
        task = SimpleNamespace(
            config={'旅馆难度': '难度 III', **config}, ocr=lambda **k: [], info_set=Mock(), log_info=Mock(),
            check_exit_policy=lambda: None,
            executor=SimpleNamespace(feature_set=object(), method=SimpleNamespace(hwnd_window=window)),
            next_frame=look, sleep=lambda n: now.__setitem__(0, now[0] + n))

        def click(label, point, guard):
            if lose_card and point == HOTEL_CLEAR_BUTTON:
                recognizer.recognize_roster_grid.return_value = []
            guard()
            clicks.append(label.removeprefix('hotel_').split('（')[0])
            waiting.append((now[0] + lag, point))
        native = SimpleNamespace(size=(1920, 1080), hwnd_window=window, target=21, point=(0, 0), check=lambda: None,
                                 send_reward_esc=lambda guard: None, click_client=click,
                                 activity_keys=lambda *a, **k: None)
        recognizer = Mock()
        recognizer.rank_cards.side_effect = lambda img, slug, corners: list(range(len(corners)))
        recognizer.recognize_heads.return_value = registered
        recognizer.recognize_roster_grid.return_value = [SimpleNamespace(row=1, col=2, slug='detective-muninn', margin=.3)]
        button = button or ('登记入住难度' if registered else hotel_entry.NO_TEAM)
        with (patch.object(hotel, 'FrameGate', return_value=SimpleNamespace(accept=lambda f, *a, **kw: f)),
              patch.object(hotel, 'monotonic', side_effect=lambda: now[0]),
              patch.object(roster, 'monotonic', side_effect=lambda: now[0]),
              patch.object(hotel, 'check_key_runtime'),
              patch.object(hotel.hotel_fight, 'RoomPlayer', return_value=SimpleNamespace(clock=False, step=lambda *a: {'page': 'unknown'})),
              patch.object(hotel.go_home.HomeRun, 'run'),
              patch.object(hotel.battle_mode, 'ensure_simple'),
              patch.object(hotel, 'CharacterRecognizer', return_value=recognizer),
              patch.object(roster, '_read', side_effect=lambda *a: page.text(*a) if where[0] != 'room' else ()),
              patch.object(roster, 'is_roster_page', side_effect=lambda *a: where[0] == 'roster'),
              patch.object(hotel_entry, '_text', lambda frame, task, box: edit if box == hotel_entry.LINEUP_TITLE else ''),
              patch.object(hotel_entry, 'entry_action', side_effect=lambda *a:
                           (button + 'III', (1518, 988)) if where[0] == 'tier' else None),
              patch.object(hotel.hotel_door, 'room_evidence', side_effect=lambda *a:
                           ((1, 12), 'III') if where[0] == 'room' else (None, None)),
              patch.object(hotel.hotel_special, 'stop_reason', side_effect=lambda *a: '停止' if where[0] == 'room' else None)):
            said = hotel.run_hotel(task, native, SimpleNamespace(assert_valid=lambda: None),
                                   SimpleNamespace(assert_clear=lambda: None))
        self.task, self.recognizer, self.seconds = task, recognizer, now[0]
        return said, clicks

    AUTO = {roster.CFG_AUTO_ROSTER: True}
    STEPS = ['配置阵容·难度III', '上阵1号位', '上阵2号位', '上阵3号位', '上阵4号位', '选人登记入住']

    def test_configured_team_is_rearranged_only_for_a_different_lead(self):
        current = TeamState('cinderella', ('cinderella', 'tinsley', 'gratia', 'cynthia-ii'), 'hotel_tier', .94)
        pick = {**self.AUTO, '主 C': '侦探'}
        page = Page(team=OWN_TEAM)
        said, clicks = self.run_flow(page, pick, registered=current)
        self.assertEqual(said, '停止')
        self.assertEqual(clicks[:2], ['配置阵容·难度III', '清空编队'])
        self.assertEqual((page.team()[0], self.task._hotel_team.active), ('雾宁', 'detective-muninn'))
        page = Page(team=OWN_TEAM)
        said, clicks = self.run_flow(page, pick, registered=current, lose_card=True)
        self.assertEqual((said, clicks), ('停止', ['配置阵容·难度III', '选人登记入住']))
        self.assertEqual(page.team(), OWN_TEAM)
        self.task.log_info.assert_called_once()
        for cfg, title in ((self.AUTO, '配置阵容'), ({**self.AUTO, '主 C': '灰姑娘'}, '配置阵容'),
                           ({'主 C': '侦探'}, '配置阵容'), (pick, '')):
            page = Page(team=OWN_TEAM)
            said, clicks = self.run_flow(page, cfg, registered=current, edit=title)
            self.assertEqual((said, clicks), ('停止', ['登记入住难度III']))
            self.assertEqual(self.task._hotel_team, current)
            self.assertEqual(self.task.log_info.call_count, int(cfg.get('主 C') == '侦探'))

    def test_lead_picture_opens_the_lineup_page(self):
        """换队从主控的头像进去，不能点到「登记入住」。"""
        with patch.object(hotel_entry, '_text', lambda frame, task, box: '配置阵容' if box == hotel_entry.LINEUP_TITLE else ''):
            x, y = hotel_entry.lineup_point(None, None)
        self.assertEqual((x, y), HOTEL_TIER_CENTERS[0])
        self.assertFalse(1510 <= x <= 1765 and 953 <= y <= 1026)
        with patch.object(hotel_entry, '_text', lambda *a: '登记入住'):
            self.assertIsNone(hotel_entry.lineup_point(None, None))

    def test_tier_without_a_team_is_set_up_and_registered(self):
        for page in (Page(), Page(late=3), Page(opening=3)):
            said, clicks = self.run_flow(page, self.AUTO)
            self.assertEqual((said, clicks, page.team()), ('停止', self.STEPS, OWN_TEAM))
            self.assertEqual(self.task._hotel_team.members, ('cinderella', 'tinsley', 'gratia', 'cynthia-ii'))
            self.assertEqual(self.recognizer.learn_wheel_from_frame.call_count, 1)
            self.recognizer.recognize_wheel.assert_not_called()

    def test_wrong_card_is_taken_down_inside_the_flow(self):
        page = Page((ACCOUNT[1], ACCOUNT[0], *ACCOUNT[2:]))
        said, clicks = self.run_flow(page, self.AUTO)
        self.assertEqual((said, clicks[1:4], page.team()), ('停止', ['上阵1号位', '撤下1号位', '上阵1号位'], OWN_TEAM))
        # 点击落到了旁边那张卡上：不要的人取下来；碰巧点到要用的人就留着；把配好的人点掉了就再点上去。
        for step, undo in ((1, ['撤下1号位']), (2, []), (3, ['撤下3号位']), (4, [])):
            page = Page(slips=(step,))
            said, clicks = self.run_flow(page, self.AUTO)
            self.assertEqual((said, sorted(page.team())), ('停止', sorted(OWN_TEAM)))
            self.assertEqual([c for c in clicks if c.startswith(('撤下', '清空'))], undo)
            self.assertEqual(self.task._hotel_team.members, tuple(roster.resolve_character(name).slug for name in page.team()))

    def test_click_that_was_not_received_is_repeated(self):
        for step in range(5):
            for times in (1, 3):
                page = Page(lost=range(step, step + times))
                said, clicks = self.run_flow(page, self.AUTO)
                self.assertEqual((said, page.team()), ('停止', OWN_TEAM))
                self.assertEqual(clicks, self.STEPS[:step] + [self.STEPS[step]] * times + self.STEPS[step:])

    def test_slow_page_is_not_clicked_twice(self):
        page = Page()
        self.assertEqual(self.run_flow(page, self.AUTO, lag=1.6), ('停止', self.STEPS))
        self.assertEqual(page.team(), OWN_TEAM)

    def test_page_that_stops_reacting_ends_with_the_step_it_stopped_at(self):
        for step in range(1, 5):
            said, clicks = self.run_flow(Page(lost=range(step, 999)), self.AUTO)
            self.assertRegex(said, f'^选人页 20 秒没有进展，停在「上阵{step}号位（第.排第.个）」。$')
            self.assertEqual(clicks, self.STEPS[:step] + [self.STEPS[step]] * 4)
        # 登记入住：页面没变、按钮还亮着才再点，最多两次
        said, clicks = self.run_flow(Page(lost=range(5, 999)), self.AUTO)
        self.assertEqual((said, clicks), ('已点击并重试登记入住，仍未核实房间进度，已停止输入。', self.STEPS + self.STEPS[-1:] * 2))
        said, clicks = self.run_flow(Page(lost=range(999)), self.AUTO)
        self.assertEqual((said, clicks), ('未确认旅馆下一步，已停止输入。请检查当前界面。', self.STEPS[:1] * 4))

    def test_going_round_in_circles_ends_too(self):
        def lead_drops_out(page, where):
            if sum(member is not None for member in page.slots) == 3:
                page.slots[0] = None

        def page_closes(page, where):
            if sum(member is not None for member in page.slots) == 2:
                where[0] = 'tier'

        for page, after, end in ((Page(slips=range(999)), None, '^选人页 20 秒没有进展，停在「撤下1号位'),
                                 (Page(), lead_drops_out, '^选人页 20 秒没有进展，停在「'),
                                 (Page(), page_closes, '^未确认旅馆下一步')):
            said, clicks = self.run_flow(page, self.AUTO, **({'after': after} if after else {}))
            self.assertRegex(said, end)
            self.assertLess(len(clicks), 60)
            self.assertLess(self.seconds, 60)

    def test_option_off_names_the_reason_and_clicks_nothing(self):
        said, clicks = self.run_flow(Page(), {roster.CFG_AUTO_ROSTER: False})
        self.assertIn('难度 III 还没有配队，「旅馆自动选人」又是关着的', said)
        self.assertEqual(clicks, [])

    def test_reward_not_picked_names_the_reason_and_clicks_nothing(self):
        """住宿激励里有两样要玩家自己挑，没挑过时进不去：不替玩家选，也不当成没配队。"""
        for auto in (True, False):
            said, clicks = self.run_flow(Page(), {roster.CFG_AUTO_ROSTER: auto}, button=hotel_entry.NO_REWARD)
            self.assertEqual((said, clicks), ('难度 III 的「自选奖励」还没挑。请先在游戏里挑好，再启动。', []))
            self.assertLess(self.seconds, 5)


class TeamMemoryTests(unittest.TestCase):
    full = TeamState('cinderella', ('cinderella', 'tinsley', 'gratia', 'cynthia-ii'), 'hotel_tier', .9)

    def setUp(self):
        self.task = SimpleNamespace(info_set=Mock())
        self.recog = Mock()
        self.recog.recognize_heads.return_value = self.recog.recognize_wheel.return_value = None
        self.team = hotel_team.Team(self.task, lambda: self.recog)
        self.frame = np.zeros((1080, 1920, 3), np.uint8)

    def configured(self, **config):
        self.task.config = config
        self.task.log_info = Mock()
        return hotel_team.Team(self.task, lambda: self.recog)

    def test_no_auto_uses_actual_lead_and_logs_once(self):
        team = self.configured(**{'主 C': '侦探', '旅馆自动选人': False})
        self.assertIsNone(roster.roster_action(self.frame, self.task))
        team.update(TeamState('cinderella', ('cinderella', None, None, None), 'hotel_tier', .9, False))
        team.update(self.full)
        self.assertEqual(self.task._hotel_team, self.full)
        self.task.log_info.assert_called_once_with('登记的主控是灰姑娘，和设置的主 C 不一样，这局按灰姑娘选牌')

    def test_fallback_does_not_mask_a_later_lead_or_teach_the_wheel(self):
        team = self.configured(**{'主 C': '雷可司'})
        self.assertEqual(self.task._hotel_team.active, 'rex')
        team.fresh = True
        team.entered_room(self.frame)
        self.recog.recognize_wheel.assert_called_once()
        self.recog.learn_wheel_from_frame.assert_not_called()
        team.update(TeamState(None, (None, 'tinsley', 'gratia', None), 'hotel_tier', .9, False))
        self.assertEqual(self.task._hotel_team.active, 'rex')
        self.task.log_info.assert_not_called()
        team.update(TeamState('alf', ('alf', None, None, None), 'hotel_bar', .9, False))
        self.assertEqual(self.task._hotel_team.active, 'alf')
        team.update(TeamState(None, (None, 'tinsley', 'gratia', 'firtho'), 'hotel_bar', .9, False))
        self.assertEqual(self.task._hotel_team.active, 'alf')

    def test_lineup_first_name_wins_even_when_the_lead_setting_differs(self):
        team = self.configured(**{'主 C': '边沁', '旅馆目标阵容': '海基，汀思黎，法索，梭闪'})
        self.assertEqual(self.task._hotel_team.active, 'detective-muninn')
        team.update(self.full)
        self.assertEqual(self.task._hotel_team.active, 'detective-muninn')
        self.task.log_info.assert_not_called()

    def test_follow_does_not_turn_an_old_lineup_into_a_lead_override(self):
        for config in ({}, {'主 C': '跟随队伍'}):
            team = self.configured(**config, 旅馆目标阵容='海基，汀思黎，法索，梭闪')
            team.update(self.full)
            self.assertEqual(self.task._hotel_team, self.full)
            self.task.log_info.assert_not_called()

    def test_new_score_key_is_used_for_cards_shop_and_free_souvenirs(self):
        from src.daily_flow.modules import hotel_lead, hotel_shop, hotel_special
        # 借侦探的表核对接线，角色自己的分数另测。
        self.configured(**{'主 C': '阿芙', '旅馆选牌策略': '输出优先'})
        # 三档与真实标签还会加分；使用显著差异专门验证阿芙评分表接线，而非两种角色最后分相同。
        sample_scores = dict(hotel_lead.SCORES['detective-muninn'], 藏匿的尖刺=100.)
        self.enterContext(patch.dict(hotel_lead.SCORES, alf=sample_scores))
        names = ('火彩晶', '寒水方', '火欧珀')
        choice = hotel.hotel_strategy.choose_card_index('催化剂', names, self.task._hotel_team)
        self.assertEqual(choice.matched_name, '寒水方')
        items = [hotel_shop.Item('催化剂', name, 120, ()) for name in names]
        self.assertEqual(hotel_shop.ranked(items, self.task), [items[1], items[0]])
        for x, _ in hotel_special.SOUVENIR_CENTERS:
            self.frame[780:800, x - 4:x + 4] = 230
            self.frame[530:630, x - 100:x + 100] = 200
        self.task.ocr = lambda: None
        with (patch.object(hotel_special, '_read', lambda *_: ('查看纪念品',)),
              patch.object(hotel_special, 'choice_button', lambda *_: '选择'),
              patch.object(hotel_special, 'souvenir_names', lambda *_: ('强运纸牌', '藏匿的尖刺', '损坏的时间'))):
            self.assertEqual(hotel_special.free_souvenir(self.frame, self.task),
                             ('选择纪念品', hotel_special.SOUVENIR_CENTERS[1]))

    def test_random_event_uses_the_lead_tags(self):
        from src.daily_flow.modules.hotel_event_strategy import choose_event_option
        # 前一个选项偏高频，后一个偏低频和破韧，和主控的标签对上的加 1.5 分。
        for lead, scores in (('侦探', (-15., -14.5)), ('阿芙', (-15., -14.5)), ('雷可司', (-13.5, -16.))):
            with self.subTest(lead=lead):
                self.configured(**{'主 C': lead})
                choice = choose_event_option(('多多益善', '有把握的最好'), speaker='狂热的赌徒', team=self.task._hotel_team)
                self.assertEqual(choice.scores, scores)

    def test_unknown_team_counts_as_a_cinderella_team_and_is_looked_for_only_a_few_times(self):
        for _ in range(9):
            self.team.entered_room(self.frame)
            self.team.read_bar(self.frame)
        team = self.task._hotel_team
        self.assertEqual((team.active, team.complete), ('cinderella', False))
        self.assertEqual((self.recog.recognize_wheel.call_count, self.recog.recognize_heads.call_count), (3, 3))

    def test_register_page_is_enough_for_the_whole_run(self):
        self.recog.recognize_heads.return_value = self.full
        self.team.read_tier(self.frame)
        self.team.fresh = True
        for _ in range(3):
            self.team.entered_room(self.frame)
            self.team.read_bar(self.frame)
        self.assertEqual(self.task._hotel_team, self.full)
        self.assertEqual(self.recog.recognize_heads.call_count, 1)
        self.recog.learn_wheel_from_frame.assert_called_once_with(self.frame, self.full.members)
        self.recog.recognize_wheel.assert_not_called()

    def test_wheel_is_not_learned_when_the_first_room_opens_with_a_fight(self):
        self.team.update(self.full)
        self.team.fresh = True
        self.team.entered_room(None)
        self.team.entered_room(self.frame)
        self.recog.learn_wheel_from_frame.assert_not_called()

    def test_lead_that_was_not_read_is_taken_as_cinderella(self):
        self.team.update(TeamState(None, (None, 'tinsley', None, None), 'hotel_tier', .9, False))
        self.assertEqual((self.task._hotel_team.active, self.task._hotel_team.complete), ('cinderella', False))
        self.team.update(self.full)
        self.team.update(TeamState('tinsley', ('tinsley', None, None, None), 'hotel_bar', .9, False))
        self.assertEqual(self.task._hotel_team, self.full)

    def test_only_real_pictures_are_read(self):
        for frame in (None, ('door', (1, 8), 'I'), np.zeros((540, 960, 3), np.uint8)):
            self.team.read_tier(frame)
            self.team.entered_room(frame)
        self.recog.recognize_heads.assert_not_called()
        self.recog.recognize_wheel.assert_not_called()


if __name__ == '__main__':
    unittest.main()
