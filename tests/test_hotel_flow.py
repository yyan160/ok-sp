from contextlib import nullcontext
import itertools
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import numpy as np

from src.daily_flow import reconnect, stop_outcome
from src.daily_flow.failure import known_cause
from src.daily_flow.journal import ActionJournal
from src.daily_flow.window_retry import INTERRUPTIONS
from src.daily_flow.modules import go_home, hotel
from src.daily_flow.modules.hotel_door import parse_progress
from src.daily_flow.modules.hotel_progress import HotelProgress
from src.daily_flow.modules.hotel_walk import GONE, PASSED, RUNS, Door, Look
from src.daily_flow.modules.marker_walk import ARRIVED, Intent, stop

PROMPTED = 'door', 'lost', 'seen', 'chest', 'supplies', 'shop_door'   # 读得到选门提示的画面
NO_DOOR = '换了几个地方环视，都没看到门标，已停下'


def scene(kind, progress=None, tier=None):
    return (kind, progress, tier)


class HotelFlowTests(unittest.TestCase):
    near = {}      # 走向哪样东西时，哪些画面算到了旁边
    offers = {}    # 哪些画面中间有交互提示，写着什么
    holding = staticmethod(lambda now: False)    # 玩家这时有没有按着键盘或鼠标
    last_input = staticmethod(lambda now: 0)    # 最近一次键鼠操作的时间
    away = staticmethod(lambda now: None)    # 玩家切到别的窗口时返回原因
    child = False  # 游戏在子会话里
    event_mark = staticmethod(lambda frame: None)   # 画面里看得到哪样东西的标记
    signs = {'lobby': tuple(hotel.hotel_entry.PLATES)}   # 大厅的画面里，哪几块层级牌子读得出

    def visit(self, task, look, click, say, *, clock):
        say('看过货架')
        return ['玻璃人偶'], '剩下的买不起或不需要'

    def setUp(self):
        self.enterContext(patch.object(hotel.fight_icon, 'visible', return_value=False))
        self.enterContext(patch.object(hotel.hotel_fight, 'RoomPlayer', return_value=SimpleNamespace(clock=False, step=lambda *a: {'page': 'unknown'})))

    def simulate(self, scenes, *, count=5, lose_on_move=False, config=None, battle_result="返回观察", courtesy_slot=2, screenshot=None,
                 evidence=lambda f, *a: f[1:], on_battle=lambda *a, **kw: None, on_check=lambda now: None,
                 receipt=None, prompt_fn=None, simple=True, card_names=None, auto_simple=True, home_error=None,
                 journal=None, on_input=lambda target: None, executor=None, hwnd=17, pid=21, started=1, match=None, stamp=None):
        """动作里的 'w' 表示走了一趟门。走门和认门都是替身，真的那两份各有自己的测试。"""
        frames = iter(frame for stage in scenes for frame in [stage] * count)
        now = [0]
        actions = []
        self.taken, self.walked, self.sent_at = [], [], []  # 每次取帧的时间；每趟走门结束的时间；每次操作的时间
        self.shown = []  # 任务入口收到的提醒：(时间, 是否等待玩家过门)
        window = SimpleNamespace(hwnd=hwnd, pid=pid, started=started)
        executor = executor or SimpleNamespace(feature_set=object())
        executor.method = SimpleNamespace(hwnd_window=window)

        class Picture(tuple):
            shape = (1080, 1920, 3)

        def next_frame():
            self.taken.append(now[0])
            self.assertLess(len(self.taken), 9000, '一直没有结束')
            frame = next(frames, scene('unknown'))
            if stamp:
                executor._last_frame_time = stamp(frame[0], len(self.taken))
                return Picture(frame)
            return frame
        self.logs = []
        task = SimpleNamespace(
            config=config or {}, executor=executor,
            next_frame=next_frame,
            show_hotel_handoff=lambda *, waiting: self.shown.append((now[0], waiting)),
            sleep=lambda n: now.__setitem__(0, now[0]+n),
            check_exit_policy=lambda: None, info_set=Mock(), log_info=self.logs.append,
        )
        self.info = task.info_set
        if hasattr(self, 'ocr'):
            task.ocr = self.ocr
        task.executor.trigger_tasks = [SimpleNamespace(config={'没开简化模式时自动打开': auto_simple})]
        if screenshot is not None:
            task.screenshot = screenshot
        def check():
            if lose_on_move and now[0] > .8:
                raise RuntimeError('lost focus')

        def record(target, guard):
            guard()
            actions.append(target)
            self.sent_at.append(now[0])
            on_input(target)

        def keys(keys, seconds, check, release_when=None):
            if keys == ('w',):
                self.assertTrue(callable(release_when))
                self.assertLessEqual(seconds, 6.)
                task.sleep(seconds)
            record(keys[0], check)

        self.room_views, self.walkers, self.supply = [], [], []

        def eyes(capture, task, kind=None, ahead=None, shop=None):
            room = None
            if ahead:                                 # 走门时知不知道这间是补给房
                self.supply.append(shop)
            if kind:                                  # 房间里的东西：画面名就是它时算走到了，有 F 提示
                def thing(door=None):
                    nonlocal room
                    frame = capture()
                    room = room or frame[1]
                    return Look(now[0], len(self.taken), here=bool(room) and frame[1] == room, full=door is None,
                                doors=(Door(kind, 950, 230),) if self.event_mark(frame) == kind else (),
                                prompt=frame[0] in self.near.get(kind, ()))
                return thing

            def see(door=None):
                nonlocal room
                frame = capture()
                room = room or frame[1]
                if ahead is None:
                    self.room_views.append((len(self.taken), room))
                see.shop = see.shop or frame[0] == 'supplies'
                found = self.direction(frame)
                return Look(now[0], len(self.taken), here=frame[0] in PROMPTED+('supply', 'blind') and frame[1] == room,
                            doors=(Door(found[0][2:], 950, 230),) if found else (), full=door is None, picture=frame)
            see.shop = False
            see._still = lambda frame, now: frame[0] != 'moving'
            return see

        def walk(native, see, guard, walker, note):
            record('w', guard)
            self.walkers.append(walker)
            door, missed = None, 0
            while (look := see(door)).here and missed < 3:
                missed = 0 if look.doors else missed+1
                door = look.doors[0] if look.doors else door
                note('走向门' if look.doors else '环视找门')
                task.sleep(.5)
                guard()
            self.walked.append(now[0])
            if look.picture[0] == 'dim':              # 读不到房号，也没见它变成下一间
                return Intent(GONE, '读不到房号，停下看看在哪')
            return stop(NO_DOOR) if look.here else Intent(PASSED, '已离开这间房')

        def walk_to(native, see, guard, kind, note, seconds, walker=None):
            record(('to', kind), guard)
            if walker:
                while not walker.done:
                    walker.decide(see(walker.door), walking=walker.sent.action in RUNS)
                    task.sleep(.35)
                return walker.done
            for _ in range(6):
                look = see()
                note('走向'+kind)
                if look.prompt:
                    return Intent(ARRIVED, '出现 F 提示')
                if not look.here:
                    break
                task.sleep(.5)
            return stop(f'走了 {seconds:.0f} 秒还没有出现 F 提示，已停下')

        native = SimpleNamespace(size=(1920,1080), hwnd_window=window, target=hwnd, identity=window, point=(0, 0), check=check, is_child_session=self.child,
                                 send_reward_esc=lambda check: record('esc',check),
                                 click_client=lambda label,point,check:record(label,check),
                                 center_cursor=lambda units, check: check(),
                                 activity_keys=keys, view_turn=lambda units, check: record(('turn', units), check),
                                 run=lambda keys, seconds, check, release_when: record(keys, check))
        if journal is None:
            journal = SimpleNamespace(assert_clear=lambda: None)
        lease = SimpleNamespace(assert_valid=lambda: None)
        entries = {'home':('打开主菜单','esc'), 'menu':('打开待办事项',(559,481)),
                   'todo_tab':('切换希尔伯特旅馆页签',(952,239)),
                   'todo_card':('点击希尔伯特旅馆卡片',(574,526)),
                   'wagon':('进入希尔伯特旅馆','f'),
                   'renew':('续订客房',(1742,988)), 'other_renew':('续订客房',(1742,988)),
                   'tier':('选择难度I',(116,959)),
                   'hard':('登记入住难度III',(1518,988)), 'register':('登记入住难度I',(1518,988))}
        plate = lambda f, task, name: ((f'选择{name}层级', hotel.hotel_entry.PLATES[name])
                                       if name in self.signs.get(f[0], ()) else None)
        wanted = task.config.get(hotel.hotel_difficulty.LEVEL, '辉煌岁月')
        cards = {'c':('选择催化剂',(960,512)), 'cc':('确认催化剂',(1638,989)),
                  'l':('选择礼宾卡',hotel.hotel_cards.CARD_CENTERS[courtesy_slot-1]), 'lc':('确认礼宾卡',(1638,989))}
        cards.update(l2=cards['l'], lc2=cards['lc'], c2=cards['c'], cc2=cards['cc'])
        battle = Mock(side_effect=lambda *a, **kw: record('combat', lambda: None) or on_battle() or battle_result)
        self.mode_steps = []
        def home(run):
            self.assertFalse(run.leave)
            self.mode_steps.append(('返回', list(actions)))
            if home_error:
                raise RuntimeError(home_error)

        def step(f, *args):
            detector.clock = f[0] in ('battle', 'clock', 'classic', 'template')
            return {'page': 'combat' if f[0] in ('battle', 'classic', 'template') else 'unknown'}
        detector = SimpleNamespace(step=step)

        def hit(f, features, spec, threshold):
            if spec.name in ('sp_auto_combat_e_key', 'sp_auto_combat_shift'):
                return True
            return spec.name == 'sp_auto_settings_simple_hud' and f[0] == 'template'

        patches = [
            patch.object(hotel, 'FrameGate', return_value=hotel.FrameGate() if stamp else
                         SimpleNamespace(accept=lambda frame,*a,**kw:frame)),
            patch.object(hotel, 'monotonic', side_effect=lambda: now[0]),
            patch.object(hotel, 'check_key_runtime', side_effect=lambda task: on_check(now[0])),
            patch.object(hotel, 'player_pressing', side_effect=lambda: self.holding(now[0])),
            patch.object(hotel.player_input, 'last_input_tick', new=lambda: self.last_input(now[0])),
            patch.object(hotel, 'window_away', side_effect=lambda: self.away(now[0])),
            patch.object(hotel, 'sleep', side_effect=task.sleep),
            patch.object(hotel, 'DoorEyes', autospec=True, side_effect=eyes),
            patch.object(hotel, 'walk_through', autospec=True, side_effect=walk),
            patch.object(hotel, 'walk_to', autospec=True, side_effect=walk_to),
            patch.object(hotel.hotel_special, 'offers', side_effect=lambda f, *a: self.offers.get(f[0], '')),
            patch.object(hotel.hotel_special, 'healed', side_effect=lambda f, *a: f[0] == 'healed'),
            patch.object(hotel.hotel_shop, 'is_open', side_effect=lambda f, *a: f[0] == 'shop'),
            patch.object(hotel.hotel_shop, 'visit', side_effect=self.visit),
            patch.object(hotel.battle_mode, 'available', return_value=True),
            patch.object(hotel.battle_mode, 'switch_mode', new=lambda *a, **kw: self.mode_steps.append(('设置', list(actions))) or '已是简化模式'),
            patch.object(go_home.HomeRun, 'run', new=home),
            patch.object(hotel, 'unique_hit', new=match or hit),
            patch.object(hotel.fight_icon, 'simple_mode', new=lambda f: simple and f[0] in ('battle', 'clock')),
            patch.object(hotel.fight_icon, '_count', new=lambda f: True if f[0] in ('counter', 'done') else None),
            patch.object(hotel.fight_icon, 'cleared', new=lambda f: f[0] == 'done'),
            patch.object(hotel.hotel_entry, 'entry_action', side_effect=lambda f, t, hit, level=None:
                         entries.get(f[0]) or plate(f, t, level or wanted)),
            patch.object(hotel.hotel_entry, 'renew_tier', new=lambda f, t: 'I'),
            patch.object(hotel.hotel_entry, 'lobby_level', side_effect=plate),
            patch.object(hotel.hotel_entry, 'room_start', side_effect=lambda f,*a: f[0]=='start'),
            patch.object(hotel.hotel_entry, 'outside_run', side_effect=lambda f,*a: f[0] in ('home','lobby','tier','register')),
            patch.object(hotel.hotel_cards, 'cards_action', side_effect=lambda f,*a,**kw: cards.get(f[0])),
            patch.object(hotel.hotel_cards, 'card_names', new=card_names or (lambda f,t,k:
                         (('火欧珀','猛火油','日出红') if f[0].endswith('2') else ('千层山','猫眼晶','斜长晶'))
                         if k == '催化剂' else (('弹奏竖琴','开幕鸣铳','鸢盾与骑枪') if f[0].endswith('2')
                                             else ('火海流淌','火中锻剑','盾上家徽')))),
            patch.object(hotel.hotel_door, 'room_evidence', side_effect=evidence),
            patch.object(hotel.hotel_door, 'room_prompt', side_effect=prompt_fn or (lambda f,*a,**kw:
                         f[0] in PROMPTED and bool(f[1]) and f[1][0] < f[1][1])),
            patch.object(hotel.hotel_special, 'stop_reason', side_effect=lambda f,*a:
                         hotel.hotel_special.SHOP_PAGE if f[0]=='shop' else
                         '非免费，停止' if f[0]=='paid' else
                         hotel.hotel_special.MODALS['住宿激励'] if f[0]=='popup' else
                         hotel.hotel_special.SOUVENIR_STOP if f[0].startswith('souvenir') else None),
            patch.object(hotel.hotel_special, 'free_souvenir', side_effect=lambda f,*a,**kw:
                         {'souvenir':('选择纪念品',(516,580)), 'souvenir_ok':('确认纪念品',(1638,989))}.get(f[0])),
            patch.object(hotel.hotel_fight, 'RoomPlayer', return_value=detector),
            patch.object(hotel.combat, 'run_combat', autospec=True, side_effect=battle),
            patch.object(hotel.fight_icon, 'visible', new=lambda f: f[0] in ('soon', 'counter', 'done')),
        ]
        for item in patches:
            item.start()
        try:
            message = (hotel.run_hotel(task,native,lease,journal) if receipt is None
                       else hotel.run_hotel(task,native,lease,journal,receipt=receipt))
        finally:
            for item in reversed(patches):
                item.stop()
        if battle.called:
            self.assertTrue(all(c.kwargs.get('allow_manual_skills', True) for c in battle.call_args_list))
            self.assertTrue(all(c.kwargs['player'] for c in battle.call_args_list))
        return message, actions

    @staticmethod
    def direction(frame, *args, **kwargs):
        if frame[0] == 'shop_door':
            return '靠近补给门', 'w'
        if frame[0] in ('door', 'supplies'):
            return '靠近战斗门', 'w'

    def test_one_walk_leads_to_the_next_room_and_its_fight(self):
        door, room = scene('door',(1,10),'I'), scene('start',(2,10),'I')
        for name, after, expected in (('加载后读到新房号', [scene('unknown'), room, scene('battle')], ['w','f','combat']),
                                      ('进门就开打', [scene('battle'), scene('door',(2,10),'I'), scene('battle')],
                                       ['w','combat','w','combat'])):
            with self.subTest(name):
                _, actions = self.simulate([door, *after, scene('paid')])
                self.assertEqual(actions, expected)
                self.info.assert_any_call('旅馆寻路', '走向门')
                # 走完马上取新画面，中间不等待：刚进门就开打时晚一秒都会挨打。
                self.assertIn(self.walked[0], self.taken[self.taken.index(self.walked[0])+1:])

    def test_the_room_behind_the_door_counts_before_its_number_is_read_twice(self):
        """进门就开打时左上角没有房号：读到过一次就算，一次都没读到也按下一间记。"""
        door, room, fight = scene('door',(1,10),'I'), scene('unknown',(2,10),'I'), scene('battle')
        for name, between in (('闪过一次房号', [room]), ('完全没读到', []), ('先黑屏', [scene('unknown')])):
            with self.subTest(name):
                self.fought_in = None
                def result(*a, **kw):
                    self.fought_in = [c.args[1] for c in self.info.call_args_list if c.args[0] == '旅馆房间'][-1]
                _, actions = self.simulate([door]*8+between+[fight]*3+[scene('door',(2,10),'I')]*8+[scene('paid')]*3,
                                           count=1, on_battle=result)
                self.assertEqual(actions, ['w','combat','w'])
                self.assertEqual(self.fought_in, '2/10')

    def test_walk_needs_the_prompt_in_two_frames_in_a_row(self):
        empty, door = scene('unknown',(1,10),'I'), scene('door',(1,10),'I')
        _, actions = self.simulate([empty]*3+[door, empty, door, empty]+[scene('paid')]*2, count=1)
        self.assertEqual(actions, [])

    def test_the_level_on_the_screen_counts_not_the_setting(self):
        """设置只管从大厅进去时打哪个层级。停在别的层级里启动就打那个，说一句；存好进度重进时也回那里。"""
        chosen = {hotel.hotel_difficulty.LEVEL: '摩登时代'}
        door, lost = scene('door',(2,12),'I'), scene('lost',(2,12),'I')
        for level, notes in (('窃语与秘辛', ['现在在「窃语与秘辛」，和设置里的「摩登时代」不一样，就打现在这个']), ('摩登时代', [])):
            said = lambda: [c.args[1] for c in self.info.call_args_list if c.args[0] == '旅馆层级']
            with (self.subTest(level),
                  patch.object(hotel.hotel_door, 'room_level', new=lambda f, task: level if f[1] else None),
                  patch.object(hotel.hotel_entry, 'page_level', new=lambda f, task: level if f[0] in ('tier','register') else None),
                  patch.object(hotel.hotel_special, 'pause_save_action', new=lambda f, task:
                               ('保留进度',(210,898)) if f[0]=='pause' else None),
                  patch.object(hotel.hotel_entry, 'renew_action', new=lambda f, task, *, expected:
                               ('续订客房',(1742,988)) if f[0]=='renew' else None)):
                _, actions = self.simulate([door]*5+[lost]*5+[scene('pause')]*5+[scene('lobby')]*2
                                           +[scene('renew')]*5+[door]*5+[scene('paid')]*3, count=1, config=chosen)
                self.assertEqual(actions, ['w','esc','hotel_保留进度',f'hotel_选择{level}层级','hotel_续订客房','w'])
                self.assertEqual(said(), notes)
                _, actions = self.simulate([scene('tier'), scene('register'), scene('paid')], config=chosen)
                self.assertEqual(actions, ['hotel_选择难度I','hotel_登记入住难度I'])
                self.assertEqual(said(), notes)

    def test_reenter_goes_only_through_the_sign_and_the_page_of_the_level_it_saved(self):
        """自己走进了设置以外的层级，再存进度重进：读到那个层级的牌子才点，设置里那块认不认得出都一样；续订页写着别的层级就不点。"""
        kept, chosen = '窃语与秘辛', '摩登时代'
        self.signs = {'chosen': (chosen,), 'kept': (kept,)}
        door, lost = scene('door',(2,12),'I'), scene('lost',(2,12),'I')
        saved, back = ['w','esc','hotel_保留进度'], [f'hotel_选择{kept}层级','hotel_续订客房','w']
        for name, pages, page, expected, said in (
                ('只读得出设置里那块', [scene('chosen')]*600, kept, saved, '保留进度重进超时，已停止输入。'),
                ('后来读出了要回的那块', [scene('chosen')]*9+[scene('kept')]*2+[scene('renew')]*5, kept, saved+back, None),
                ('设置里那块读不出', [scene('kept')]*2+[scene('renew')]*5, kept, saved+back, None),
                ('续订页是别的层级', [scene('kept')]*2+[scene('renew')]*30, chosen, saved+back[:1],
                 f'保留的是「{kept}」的进度，打开的却是「{chosen}」，没有续订。')):
            with (self.subTest(name),
                  patch.object(hotel.hotel_door, 'room_level', new=lambda f, task: kept if f[1] else None),
                  patch.object(hotel.hotel_entry, 'page_level', new=lambda f, task: page if f[0]=='renew' else None),
                  patch.object(hotel.hotel_special, 'pause_save_action', new=lambda f, task:
                               ('保留进度',(210,898)) if f[0]=='pause' else None),
                  patch.object(hotel.hotel_entry, 'renew_action', new=lambda f, task, *, expected:
                               ('续订客房',(1742,988)) if f[0]=='renew' else None)):
                message, actions = self.simulate([door]*5+[lost]*5+[scene('pause')]*5+pages+[door]*5+[scene('paid')]*3,
                                                 count=1, config={hotel.hotel_difficulty.LEVEL: chosen})
                self.assertEqual(actions, expected)
                self.assertEqual(message, said or message)

    def test_settlement_stops_on_first_picture_even_while_walking_or_reentering(self):
        self.addCleanup(INTERRUPTIONS.clear)
        class Box(np.ndarray):
            def __getitem__(self, key):
                return scene('box')[key] if key in (0, 1) or key == slice(1, None) else np.asarray(self)[key]
        self.ocr = lambda **kw: [SimpleNamespace(name='客房寻珍')]
        box = np.zeros((1080, 1920, 3), np.uint8).view(Box)
        box[731:796, 970:1300] = 230
        door = scene('door', (2, 12), 'I')
        stuck = [door]*5 + [scene('lost', (2, 12), 'I')]*5
        for before in ([], [door]*4, stuck, stuck+[scene('pause')]*4):
            with self.subTest(frames=len(before)):
                INTERRUPTIONS.clear()
                with self.assertRaisesRegex(RuntimeError, '这是终止结算确认，未提交，请手动处理'):
                    self.renew(before + [box] + [scene('paid')]*3)
                self.assertEqual(len(self.taken), len(before)+1)
                self.assertEqual(INTERRUPTIONS.hard_stop, hotel.hotel_special.MODALS['客房寻珍'])

    def test_a_level_that_does_not_open_is_said_at_once(self):
        message, actions = self.simulate([scene('lobby')]*900, count=1)
        self.assertEqual(actions, ['hotel_选择辉煌岁月层级']*4)
        self.assertEqual(message, '点了几次「辉煌岁月层级」都没有打开。请先在游戏里点一下，看看是不是还没解锁。')
        self.assertLess(self.taken[-1], 20)

    def test_stop_hands_raw_frame_to_task_screenshot(self):
        """ok-script 保存时会经 blur_area 模糊；这里交原始帧，不做预处理。"""
        paid = scene('paid')
        shot = Mock()
        msg, _ = self.simulate([paid], screenshot=shot)
        self.assertIn('停止', msg)
        shot.assert_called_once()
        self.assertEqual(shot.call_args.kwargs['name'], '旅馆待接手')
        # 交出的是本流程读到的帧对象本身（测试帧为元组，预先遮挡会改成数组或报错）。
        self.assertIn(shot.call_args.kwargs['frame'], (paid, scene('unknown')))
        self.assertIs(type(shot.call_args.kwargs['frame']), tuple)

    def test_passing_without_a_new_room_is_bounded(self):
        def again(room):
            return [scene('door',room,'I')]*4+[scene('unknown')]
        msg, actions = self.simulate(again((1,10))*6, count=1)
        self.assertEqual(actions, ['w']*hotel.MAX_PASSES+['esc'])
        self.assertIn('最后画面：画面读不清', msg)
        self.info.assert_any_call('旅馆重进', '几次走过门口仍在原来的房间，准备保留进度并续订重进（第 1/1 次）')
        _, actions = self.simulate(again((1,10))*2+again((2,10))*3, count=1)
        self.assertEqual(actions, ['w']*5)     # 换了房重新计数；最后一直读不到房号，不按 Esc

    def test_long_walk_is_not_cut_by_the_room_limit(self):
        _, actions = self.simulate([scene('door',(1,10),'I')]*20+[scene('unknown')]*4+[scene('start',(2,10),'I')])
        self.assertGreater(self.walked[0], 40)
        self.assertEqual(actions[:2], ['w','f'])

    def test_waiting_for_the_next_room_is_bounded(self):
        for seen, when in ((3,'刚要走画面就换了'), (6,'走到一半画面换了')):
            with self.subTest(when):
                msg, actions = self.simulate([scene('door',(1,10),'I')]*seen, count=1)
                self.assertEqual(actions, ['w'])
                self.assertIn('最后画面：画面读不清', msg)

    def test_page_before_any_door_is_followed_can_still_be_handled(self):
        """刚要走就弹出选牌页：还没往门走，选完牌再走。"""
        _, actions = self.simulate([scene('door',(1,10),'I')]*3+[scene('c')]*6+[scene('cc')]*6
                                   +[scene('door',(1,10),'I')]*5+[scene('paid')]*3, count=1)
        self.assertEqual(actions, ['w','2','f','w'])

    def test_slipping_through_a_door_while_searching_counts_as_walked(self):
        """还没看到门标就退进了下一间：新房号照认，进门就开打也照打。"""
        search = [scene('door',(1,10),'I')]*3+[scene('lost',(1,10),'I')]*2
        for after, expected in ((scene('start',(2,10),'I'), 'f'), (scene('battle'), 'combat')):
            with self.subTest(expected):
                _, actions = self.simulate(search+[after]*6+[scene('paid')]*3, count=1)
                self.assertEqual(actions, ['w',expected])

    def test_no_walk_in_the_last_room(self):
        room = (10,10)
        _, actions = self.simulate([scene('c',room,'I'), scene('cc',room,'I'), scene('door',room,'I'), scene('paid')])
        self.assertEqual(actions, ['2','f'])

    def test_highest_carries_verified_tier_across_rooms_and_blocks_conflict(self):
        mode = {'旅馆难度':'最高'}
        msg, actions = self.simulate([scene('hard')]*4 + [scene('start',(1,9),'III'),scene('battle'),
                    scene('door',(1,9),'III'),scene('battle'),scene('start',(2,9),'II')],config=mode)
        self.assertEqual(actions.count('hotel_登记入住难度III'),1)
        self.assertEqual(actions.count('combat'),2)
        self.assertIn('目标难度 III',msg)
        msg, actions = self.simulate([scene('start',(1,9),'II'),scene('paid')],config=mode)  # 已经在房间里：接着这一局
        self.assertIn('非免费',msg)
        self.assertEqual(actions,['f'])

    def test_fixed_tier_checks_room_against_choice_or_registered_fallback(self):
        mode = {'旅馆难度': '难度 V'}
        msg, actions = self.simulate([scene('start', (1, 9), 'III')], config=mode)
        self.assertIn('目标难度 V', msg)
        self.assertEqual(actions, [])
        msg, actions = self.simulate([scene('hard')]*4 + [scene('start', (1, 9), 'III'),
                                     scene('battle'), scene('door', (1, 9), 'III'), scene('battle'),
                                     scene('start', (2, 9), 'II')], config=mode)
        self.assertIn('combat', actions)
        self.assertIn('目标难度 III', msg)

    def test_retry_only_reversible_operations(self):
        msg, actions = self.simulate([scene('tier')]*22+[scene('register')]*8+[scene('lobby')]*3)
        self.assertEqual(actions,['hotel_选择难度I']*4+['hotel_登记入住难度I'])
        self.assertIn('未重复提交',msg)

    def test_opening_free_buffs_before_room_number(self):
        _, actions = self.simulate([scene(k) for k in (
            'register','cc','c','lc','cc','cc','c','cc','l','lc','paid')], count=6)
        self.assertEqual(actions, ['hotel_登记入住难度I','2','f','2','f'])

    def test_opening_buff_takeover_then_first_room(self):
        _, actions = self.simulate([scene('c'),scene('cc'),scene('start',(1,8),'I'),
                                    scene('c'),scene('cc'),scene('paid')])
        self.assertEqual(actions, ['2','f','f','2','f'])

    def test_courtesy_slot_shortcut_then_confirm(self):
        for slot in (1,2,3):
            with self.subTest(slot=slot):
                _, actions = self.simulate([scene('start',(2,8),'I'),scene('l'),scene('lc'),scene('paid')],
                                           courtesy_slot=slot)
                self.assertEqual(actions, ['f',str(slot),'f'])

    def test_a_lost_key_on_a_card_page_is_pressed_again(self):
        for pages, expected in ((['c']*4+['cc'], ['2','2','f']), (['c']+['cc']*4, ['2','f','f']),
                                (['souvenir']*4+['souvenir_ok'], ['1','1','f']), (['c']*30, ['2']*4),
                                (['c']*4+['cc','unknown','c2','cc2'], ['2','2','f','2','f'])):
            with self.subTest(pages=pages):
                _, act = self.simulate([scene('start',(2,8),'I')] + [scene(k) for k in (*pages, 'paid')])
                self.assertEqual(act, ['f'] + expected)

    def test_a_pick_is_confirmed_when_the_glow_cannot_be_read(self):
        """蓝色纪念品选中后不发白：按钮已经能确认，看不清是哪张也不能停在这一页。"""
        class Page(tuple):
            shape = (1080, 1920, 3)

        for kind, name, key in (('souvenir', '纪念品', '1'), ('c', '催化剂', '2'), ('l', '礼宾卡', '2')):
            page = Page(scene('souvenir_blue' if kind == 'souvenir' else 'blue'))
            with self.subTest(kind=kind), patch.object(hotel.hotel_special, 'choice_button',
                                                       side_effect=lambda f, t, k: '确认' if k == name else None):
                _, act = self.simulate([scene('start',(2,8),'I'), scene(kind), page, page, page, scene('paid')])
                self.assertEqual(act, ['f', key, 'f'])

    def test_started_on_a_souvenir_page_or_a_reward_popup(self):
        """停下后重开时可能正好停在这两种页面，上面没有房号。"""
        class Page(np.ndarray):
            def __getitem__(self, key):
                return scene('gained')[key] if key in (0, 1) or key == slice(1, None) else np.asarray(self)[key]
        blank = hotel.hotel_special.BLANK_CONTINUE
        with patch.object(hotel.hotel_cards, 'picking', side_effect=lambda f, t: '纪念品' if f[0].startswith('souvenir') else None):
            _, act = self.simulate([scene('souvenir'), scene('souvenir_ok'), scene('unknown')])
            self.assertEqual(act, ['1', 'f'])
            popup = np.zeros((1080, 1920, 3), np.uint8).view(Page)
            with (patch.object(hotel.hotel_special, 'blank_overlay_action',
                               side_effect=lambda f, t: blank if f[0] == 'gained' else None),
                  patch('src.daily_flow.ocr._words', return_value=())):
                for before, keys in (([], []), ([scene('souvenir'), scene('souvenir_ok')], ['1', 'f'])):  # 选到送卡的纪念品
                    with self.subTest(keys):
                        _, act = self.simulate([*before, popup], count=12)
                        self.assertEqual(act[:len(keys)+1], [*keys, 'hotel_' + blank[0]])

    def test_started_on_a_popup_goes_on_as_if_the_room_were_known(self):
        """弹出来的页面挡着房号：重塑按 F，展示页点掉，对白推进，然后照常去下一扇门。"""
        special = hotel.hotel_special
        page = lambda kind, action: lambda f, *a, **kw: action if f[0] == kind else None
        talk = '事件对白·推进(某位侦探)', (960, 1004)

        def run(*pages):
            _, actions = self.simulate(pages, count=12)
            return [action for action, _ in itertools.groupby(actions)]     # 同一页停得久会再点一次，算一次
        with (patch.object(special, 'catalyst_reforge_action', side_effect=page('reforge', special.CATALYST_REFORGE)),
              patch.object(special, 'blank_overlay_action', side_effect=page('gained', special.BLANK_CONTINUE)),
              patch.object(special, 'event_continue', side_effect=page('buff', special.EVENT_CONTINUE)),
              patch.object(special, 'phone_dialogue', side_effect=page('talk', talk))):
            for pages, expected in ((['reforge'], ['f']), (['gained'], ['hotel_点击空白处关闭']),
                                    (['buff'], ['hotel_关闭事件增益展示']), (['talk'], ['hotel_'+talk[0]]),
                                    (['c', 'cc', 'gained', 'reforge'], ['2', 'f', 'hotel_点击空白处关闭', 'f'])):
                with self.subTest(pages):
                    actions = run(*map(scene, pages), scene('door', (3, 12), 'I'))
                    self.assertEqual(actions[:len(expected)+1], [*expected, 'w'])
            with self.subTest('登记后先送的牌带出来的页面'):
                actions = run(*map(scene, ('register', 'c', 'cc', 'gained', 'reforge', 'gained')),
                              scene('start', (1, 12), 'I'), scene('paid'))
                self.assertEqual(actions, ['hotel_登记入住难度I', '2', 'f', 'hotel_点击空白处关闭', 'f',
                                           'hotel_点击空白处关闭', 'f'])
            with self.subTest('大世界里的展示页，关掉后照常去旅馆'):
                self.assertEqual(run(*map(scene, ('gained', 'home', 'menu', 'paid'))),
                                 ['hotel_点击空白处关闭', 'esc', 'hotel_打开待办事项'])
        with self.subTest('要花精力的弹窗，马上停下说清楚'):
            message, actions = self.simulate([scene('popup')])
            self.assertEqual((message, actions), (special.MODALS['住宿激励'], []))

    def test_mode_before_registering_or_renewing(self):
        kept, chosen = '窃语与秘辛', '摩登时代'
        for start in ('lobby', 'tier', 'register', 'renew'):
            end = 'renew' if start == 'renew' else 'register'
            level = chosen if start == 'lobby' else kept
            with (self.subTest(start), patch.object(hotel.hotel_entry, 'page_level',
                  new=lambda f, t: level if f[0] in ('tier', 'register', 'renew') else None)):
                pages = ['menu', 'todo_tab', 'todo_card', 'wagon', 'lobby', end, 'battle', 'paid']
                frames = [scene(start)]*2 + [scene(page) for page in pages for _ in range(5)]
                _, actions = self.simulate(frames, count=1, config={hotel.hotel_difficulty.LEVEL: chosen})
                self.assertEqual(self.mode_steps, [('返回', []), ('设置', [])])
                self.assertEqual(actions, ['hotel_打开待办事项', 'hotel_切换希尔伯特旅馆页签',
                    'hotel_点击希尔伯特旅馆卡片', 'f', f'hotel_选择{level}层级',
                    'hotel_续订客房' if start == 'renew' else 'hotel_登记入住难度I', 'combat'])
                if start == 'renew':
                    self.assertTrue(any('保留' in c.args[1] for c in self.info.call_args_list))

    def test_mode_check_needs_only_the_original_level_plate(self):
        kept, chosen = '窃语与秘辛', '摩登时代'
        self.signs = {'lobby': (kept,)}
        for page, button in (('register', '登记入住难度I'), ('renew', '续订客房')):
            with (self.subTest(page), patch.object(hotel.hotel_entry, 'page_level',
                  new=lambda f, t: kept if f[0] == page else None)):
                frames = [scene(page)]*2 + [scene(p) for p in ('lobby', page, 'paid') for _ in range(5)]
                _, actions = self.simulate(frames, count=1, config={hotel.hotel_difficulty.LEVEL: chosen})
                self.assertEqual(self.mode_steps, [('返回', []), ('设置', [])])
                self.assertEqual(actions, [f'hotel_选择{kept}层级', 'hotel_'+button])

    def test_mode_check_does_not_start_a_new_round_in_place_of_a_kept_one(self):
        for end in ('register', 'other_renew'):
            with (self.subTest(end), patch.object(hotel.hotel_entry, 'page_level',
                  new=lambda f, t: {'renew': '辉煌岁月', 'register': '辉煌岁月', 'other_renew': '摩登时代'}.get(f[0]))):
                frames = [scene('renew')]*2 + [scene(page) for page in ('menu', 'lobby', end, 'paid') for _ in range(5)]
                msg, actions = self.simulate(frames, count=1)
                self.assertEqual(actions, ['hotel_打开待办事项', 'hotel_选择辉煌岁月层级'])
                self.assertIn('未登记或续订', msg)
                self.assertIsNotNone(known_cause(msg))

    def test_renew_checks_the_level_again_after_hover(self):
        pages = [scene('renew')]*2 + [scene('menu')]*5 + [scene('renew')]*3 + [scene('other_renew')]*6
        with patch.object(hotel.hotel_entry, 'page_level', new=lambda f, t:
                          {'renew': '辉煌岁月', 'other_renew': '摩登时代'}.get(f[0])):
            msg, actions = self.simulate(pages, count=1)
        self.assertEqual(actions, ['hotel_打开待办事项'])
        self.assertIn('未登记或续订', msg)

    def test_mode_check_cannot_return_to_registration(self):
        msg, actions = self.simulate([scene('renew')]*2 + [scene('menu')]*5, count=1)
        self.assertEqual(actions, ['hotel_打开待办事项'])
        self.assertIn('未能回到原来的旅馆页面', msg)

    def test_mode_check_cannot_reach_world(self):
        for error in ('没有退回大世界', '没有认出能退回大世界的画面', '退了几页还没有回到大世界'):
            with self.subTest(error):
                with self.assertRaisesRegex(RuntimeError, error):
                    self.simulate([scene('lobby'), scene('register')], on_input=self.fail, home_error=error)
                self.assertEqual(self.mode_steps, [('返回', [])])
                self.assertIsNotNone(known_cause(error))

    def test_mode_is_checked_beside_the_wagon_before_going_in(self):
        pages = [scene(page) for page in ('wagon', 'wagon', 'lobby', 'register', 'paid') for _ in range(4)]
        _, actions = self.simulate(pages, count=1)
        self.assertEqual(self.mode_steps, [('设置', [])])  # 进去以后才查就要再出来一趟
        self.assertEqual(actions, ['f', 'hotel_选择辉煌岁月层级', 'hotel_登记入住难度I'])

    def test_mode_check_after_teleport_to_wagon_can_restart_from_menu(self):
        route = ('todo_tab', 'todo_card', 'unknown')
        before = [scene(page) for page in route for _ in range(4)] + [scene('wagon')]*2
        after = ('menu', *route, 'wagon', 'lobby', 'register', 'paid')
        _, actions = self.simulate(before + [scene(page) for page in after for _ in range(4)], count=1)
        todo = ['hotel_切换希尔伯特旅馆页签', 'hotel_点击希尔伯特旅馆卡片']
        self.assertEqual(self.mode_steps, [('设置', todo)])
        self.assertEqual(actions, [*todo, 'hotel_打开待办事项', *todo, 'f',
                                   'hotel_选择辉煌岁月层级', 'hotel_登记入住难度I'])

    def test_mode_check_at_wagon_leaves_old_card_retries_behind(self):
        before = [scene('todo_card')]*65 + [scene('wagon')]*2
        after = [scene(page) for page in ('home', 'menu', 'todo_card') for _ in range(4)]
        msg, actions = self.simulate(before + after, count=1)
        card = 'hotel_点击希尔伯特旅馆卡片'
        self.assertEqual(actions, [card, card, 'esc', 'hotel_打开待办事项', card])
        self.assertIn('未重复点击', msg)

    def test_mode_check_once_and_only_if_enabled(self):
        for start in ('home', 'lobby'):
            for options in ({'receipt': hotel.HotelRound(between_rounds=True)}, {'auto_simple': False}):
                with self.subTest(start, options=options):
                    _, actions = self.simulate([scene(start), scene('register'), scene('paid')], **options)
                    self.assertEqual(self.mode_steps, [])
                    self.assertIn('hotel_登记入住难度I', actions)

    def test_next_start_keeps_mode_only_in_the_same_program_and_window(self):
        executor = SimpleNamespace(feature_set=object())
        for start, binding, expected in (
                ('lobby', {}, ['返回', '设置']), ('lobby', {}, []), ('tier', {}, []),
                ('register', {}, []), ('renew', {}, []), ('home', {}, ['设置']), ('menu', {}, ['设置']),
                ('lobby', {'hwnd': 18}, ['返回', '设置']), ('lobby', {'hwnd': 18}, []),
                ('lobby', {'hwnd': 18, 'pid': 22}, ['返回', '设置']),
                ('lobby', {'hwnd': 18, 'pid': 22, 'started': 2}, ['返回', '设置'])):
            with self.subTest(start, binding=binding):
                _, actions = self.simulate([scene(start), scene('paid')], count=7, executor=executor, **binding)
                self.assertEqual([step for step, _ in self.mode_steps], expected)
                self.assertTrue(actions)
        self.simulate([scene('lobby'), scene('paid')], count=7, hwnd=18, pid=22, started=2)
        self.assertEqual(self.mode_steps, [('返回', []), ('设置', [])])

    def test_fight_remembers_both_simple_marks_until_classic_stop(self):
        for mark in ('battle', 'template'):
            with self.subTest(mark):
                executor = SimpleNamespace(feature_set=object())
                self.simulate([scene('start', (1, 10), 'I'), scene(mark), scene('paid')], executor=executor)
                self.assertEqual(self.mode_steps, [])
                msg, actions = self.simulate([scene('lobby'), scene('register')] + [scene('classic')]*10,
                                             executor=executor)
                self.assertEqual(self.mode_steps, [])
                self.assertIn('请先开启简化模式', msg)
                self.assertNotIn('combat', actions)
                self.assertLess(self.taken[-1], 7)
                self.simulate([scene('lobby'), scene('paid')], executor=executor)
                self.assertEqual(self.mode_steps, [('返回', []), ('设置', [])])

    def test_first_fight_accepts_the_small_e_only_at_720p(self):
        scores = {'combat_e_key': .65, 'combat_e_small': .91, 'combat_shift': .80}
        checked = {}

        def match(frame, features, spec, threshold):
            name = spec.name.removeprefix('sp_auto_')
            checked[name] = threshold
            return scores.get(name, 0) >= threshold

        pages = [scene('wagon'), scene('lobby'), scene('register'), scene('battle'), scene('paid')]
        for size in ((1280, 720), (1920, 1080), (2560, 1440), (3840, 2160)):
            with self.subTest(size=size), patch.object(hotel.hotel_fight, 'source_size', return_value=size):
                checked.clear()
                _, actions = self.simulate(pages, match=match)
                self.assertEqual(actions.count('combat'), int(size == (1280, 720)))
                self.assertEqual(checked['combat_e_key'], .71)
                self.assertEqual(checked.get('combat_e_small'), .90 if size == (1280, 720) else None)
                with patch.dict(scores, combat_e_key=.71):
                    _, actions = self.simulate(pages, match=match)
                    self.assertEqual(actions.count('combat'), 1)

        with patch.object(hotel.hotel_fight, 'source_size', return_value=(1280, 720)):
            message, actions = self.simulate([scene('battle')]*10, match=match, simple=False)
            self.assertIn('请先开启简化模式', message)
            self.assertEqual(actions, [])
            for missing, score in (('combat_shift', .66), ('combat_e_small', .89)):
                with self.subTest(missing=missing), patch.dict(scores, {missing: score}):
                    _, actions = self.simulate(pages, match=match)
                    self.assertNotIn('combat', actions)

    def test_classic_stops_after_five_seconds_even_after_settings(self):
        for start in ([], [scene('home'), scene('register')], [scene('start', (1, 10), 'I')], [scene('dim', (1, 10))]):
            for kind in ('counter', 'clock', 'battle'):
                with self.subTest(start=start, kind=kind):
                    msg, actions = self.simulate(start + [scene(kind)]*45, simple=False)
                    self.assertEqual(msg, '未确认简化战斗界面，未发送战斗按键。请先开启简化模式。位置在「设置 → 战斗 → 操作模式」。')
                    self.assertIn('设置 → 战斗 → 操作模式', known_cause(msg).action)
                    self.assertNotIn('combat', actions)
                    self.assertGreaterEqual(self.taken[-1], 5)
                    self.assertLess(self.taken[-1], 7 if start else 5.15)
                    if not start:
                        self.assertEqual(actions, [])
                    self.assertEqual(self.mode_steps, [('设置', [])] if start and start[0][0] == 'home' else [])

    def test_missing_mode_needs_continuous_fight_evidence(self):
        for gap in ('unknown', 'soon', 'done', 'clock', '断线'):
            with self.subTest(gap):
                short = [scene('classic')]*32
                scenes = [scene('home')]*5 + [scene('register')]*5 + short + [scene(gap)] + short
                with patch('src.daily_flow.reconnect.is_reconnecting', new=lambda f, t: f[0] == '断线'):
                    _, actions = self.simulate(scenes + [scene('battle')]*4 + [scene('paid')]*2, count=1)
                self.assertEqual(actions, ['esc', 'hotel_登记入住难度I', 'combat'])
                self.assertGreater(self.sent_at[-1], 5)

    def test_started_in_the_middle_of_a_fight(self):
        """战斗画面上没有房号：按一次 Esc，暂停页上有「保留进度」就是在旅馆里，关掉接着打，打完读到房号和难度再往下走。"""
        fight, pause, door = scene('battle'), scene('pause'), scene('door', (5, 12), 'III')
        self.enterContext(patch.object(hotel.hotel_special, 'pause_save_action', side_effect=lambda f, *a: f[0] == 'pause'))
        look = [fight, pause, fight]
        for name, pages, expected in (('打完去下一扇门', [*look, door], ['esc', 'esc', 'combat', 'w']),
                                      ('打完先选牌', [*look, scene('c'), scene('cc'), door],
                                       ['esc', 'esc', 'combat', '2', 'f', 'w']),
                                      ('停在暂停页', [pause, fight, door], ['esc', 'combat', 'w']),
                                      ('只认出简化模式模板', [pause, scene('template'), door], ['esc', 'combat', 'w']),
                                      ('倒计时还没出来', [scene('soon'), *look, door], ['esc', 'esc', 'combat', 'w'])):
            with self.subTest(name):
                _, actions = self.simulate(pages, config={hotel.hotel_difficulty.MODE: '最高'})
                self.assertEqual(self.mode_steps, [])
                self.assertEqual(actions[:len(expected)], expected)
        with self.subTest('难度不是设置的那一档'):
            message, actions = self.simulate([*look, door], config={hotel.hotel_difficulty.MODE: '最低'})
            self.assertEqual(actions, ['esc', 'esc', 'combat'])
            self.assertIn('与目标难度 I 不符', message)
        with self.subTest('没开简化模式'):
            message, actions = self.simulate([pause]+[fight]*180, simple=False)
            self.assertEqual(actions, ['esc'])
            self.assertIn('请先开启简化模式', message)
            self.assertEqual(self.told('旅馆复核').count('等待确认简化模式，暂不出招'), 1)
        with self.subTest('战斗画面丢了，只再接一次'):
            _, actions = self.simulate([pause]+[fight, scene('unknown')]*4, battle_result=hotel.hotel_fight.HUD_TIMEOUT)
            self.assertEqual(actions, ['esc']+['combat']*2)

    def test_a_fight_after_a_hotel_page_is_taken_over_at_once(self):
        """点过登记，或见过只有旅馆才有的页面：读不到房号也直接接着打，不用再按 Esc 看暂停页。"""
        special, fight = hotel.hotel_special, scene('battle')
        page = lambda kind, action: lambda f, *a, **kw: action if f[0] == kind else None
        with (patch.object(special, 'catalyst_reforge_action', side_effect=page('reforge', special.CATALYST_REFORGE)),
              patch.object(hotel.hotel_cards, 'picking', side_effect=lambda f, t: '催化剂' if f[0] in ('c', 'cc') else None)):
            for name, pages, expected in (('登记', ['register'], ['hotel_登记入住难度I']), ('选牌', ['c', 'cc'], ['2', 'f']),
                                          ('催化剂重塑', ['reforge'], ['f'])):
                with self.subTest(name):
                    _, actions = self.simulate([*map(scene, pages), fight, scene('door', (1, 12), 'I')], count=12)
                    self.assertEqual(actions[:len(expected)+2], [*expected, 'combat', 'w'])

    def test_a_fight_outside_the_hotel_is_left_alone(self):
        """别处的计时战斗、简化模式的画面和旅馆里一样：不接管，看过暂停页就停下说清楚。"""
        fight, door = scene('battle'), scene('door', (5, 12), 'I')
        with (self.subTest('暂停页上没有「保留进度」'),
              patch.object(hotel.hotel_special, 'pause_elsewhere', side_effect=lambda f, *a: f[0] == 'elsewhere')):
            message, actions = self.simulate([fight, scene('elsewhere'), fight])
            self.assertEqual((message, actions), (hotel.NOT_HOTEL, ['esc', 'esc']))    # 打开暂停页看一眼，再关掉
        with self.subTest('按 Esc 没反应，不按第二次'):
            message, actions = self.simulate([fight], count=900)
            self.assertEqual(actions, ['esc'])
            self.assertIn('没有认出现在停在哪个画面', message)
        with self.subTest('按 Esc 没反应，打完读到了房号'):
            _, actions = self.simulate([fight]*20+[door])
            self.assertEqual(actions[:2], ['esc', 'w'])
        with self.subTest('只闪了一下，不按'):
            _, actions = self.simulate([fight, scene('unknown')]*3, count=1)
            self.assertEqual(actions, [])

    def test_card_confirmation_requires_own_selection_and_same_kind(self):
        _, act = self.simulate([scene('start',(1,8),'I')] +
                               [scene(k) for k in ('lc', 'cc', 'c', 'lc', 'cc', 'paid')])
        self.assertEqual(act, ['f','2','f'])

    def test_different_free_buff_pages_work_in_either_order(self):
        for sequence, first, second in (
                (('c','cc','l','lc'), '催化剂','礼宾卡'),
                (('l','lc','c','cc'), '礼宾卡','催化剂')):
            with self.subTest(sequence=sequence):
                _, act = self.simulate([scene('start',(2,8),'I')] +
                                       [scene(k) for k in (*sequence, *sequence, 'paid')])
                self.assertEqual(act, ['f', '2', 'f', '2', 'f'])

    def test_missed_confirmation_can_move_on_only_to_new_unselected_kind(self):
        for sequence, first, second in (
                (('c','lc','l','lc'), '催化剂','礼宾卡'),
                (('l','cc','c','cc'), '礼宾卡','催化剂')):
            with self.subTest(sequence=sequence):
                _, act = self.simulate([scene('start',(2,8),'I')] +
                                       [scene(k) for k in (*sequence, 'paid')])
                self.assertEqual(act, ['f','2','2','f'])

    def first_room_cards(self, pages, second):
        def names(frame, task, kind):
            return second if frame[0].endswith('2') else ('绿铜矿', '猫眼晶', '发烟硫')

        def picking(frame, task):
            return '催化剂' if frame[0] in ('c', 'cc', 'c2', 'cc2', 'title') else None

        with patch.object(hotel.hotel_cards, 'picking', new=picking):
            return self.simulate([scene('unknown', (1,12), 'I')] + [
                scene(k) for k in ('c', 'cc', *pages)], card_names=names)

    def test_first_room_one_new_catalyst_after_choice_disappears(self):
        _, actions = self.first_room_cards(
            ['unknown', 'c2', 'cc2', 'unknown', 'c', 'unknown', 'c2', 'paid'], ('蛇石灰', '猫眼晶', '发烟硫'))
        self.assertEqual(actions, ['2','f','2','f'])

    def test_one_changed_card_needs_the_choice_page_gone_in_between(self):
        for names, again in ((('蛇石灰','猫眼晶','发烟硫'), []), (('蛇石灰','云母铀','发烟硫'), ['2','f'])):
            with self.subTest(names=names):
                _, actions = self.first_room_cards(['title', 'c2', 'cc2', 'paid'], names)
                self.assertEqual(actions, ['2','f'] + again)

    def test_same_reordered_or_misread_group_is_logged_once_per_page(self):
        for names in (('绿铜矿','猫眼晶','发烟硫'), ('发烟硫','绿铜矿','猫眼晶'),
                      ('绿铜石','猫眼晶','发烟硫'), ('斑铜矿','猫眼晶','发烟硫')):
            with self.subTest(names=names):
                _, actions = self.first_room_cards(['unknown', 'c2', 'title', 'c2', 'unknown', 'c2', 'paid'], names)
                self.assertEqual(actions, ['2','f'])
                self.assertEqual(len(self.logs), 2)
                self.assertIn('催化剂', self.logs[0])

    def test_choice_timeout_does_not_ask_for_a_walk(self):
        message, actions = self.first_room_cards(['unknown'] + ['c2']*90, ('绿铜矿','猫眼晶','发烟硫'))
        self.assertEqual(actions, ['2','f']+['2']*4)    # 按了没反应，试几次就停
        self.assertEqual(len(self.logs), 1)
        self.assertEqual(self.told('旅馆复核').count('等待确认是新一组催化剂，暂不重复选牌'), 1)
        self.assertIn('选牌页没有进展', message)
        self.assertFalse(self.shown)

    def test_a_page_that_keeps_waiting_for_a_choice_is_a_new_group(self):
        """12-28 群友日志：第一组的牌名没读到，确认完又来一组，一直不选，30 秒后停下。同样三张、没读到名字也一样会等在那里。"""
        first = ('绿铜矿', '猫眼晶', '发烟硫')
        for before, after in ((None, ('雾凇晶', '白柱盐', '日出红')), (first, first), (first, None), (None, None)):
            with self.subTest(before=before, after=after):
                def names(frame, task, kind):
                    return after if frame[0].endswith('2') else before
                with patch.object(hotel.hotel_cards, 'picking',
                                  new=lambda f, t: '催化剂' if f[0] in ('c', 'cc', 'c2', 'cc2') else None):
                    _, actions = self.simulate([scene('unknown', (1,12), 'I')]+[scene(k) for k in ('c', 'cc', 'unknown')]
                                               + [scene('c2')]*6 + [scene('cc2'), scene('paid')], card_names=names)
                self.assertEqual(actions, ['2','f','2','f'])
                self.assertGreater(self.sent_at[2]-self.sent_at[1], hotel.GROUP_WAIT)
                self.assertEqual(len(self.logs), 1)
                self.assertIn('没读到' if before is None or after is None else '绿铜矿/猫眼晶/发烟硫', self.logs[0])

    def test_picking_again_and_again_in_one_room_has_an_end(self):
        """确认以后总是回到没选的页面：一间房里只再选几次。"""
        pages = ['c']

        def story():
            for _ in range(900):
                yield scene(pages.pop() if len(pages) > 1 else pages[0])

        def press(target):
            pages[:] = ['cc'] if target == '2' else ['c']+['unknown']*5 if target == 'f' else pages
        with patch.object(hotel.hotel_cards, 'picking', new=lambda f, t: '催化剂' if f[0] in ('c', 'cc') else None):
            message, actions = self.simulate(story(), count=1, on_input=press, card_names=lambda *_: ('绿铜矿', '猫眼晶', '发烟硫'))
        self.assertEqual(actions, ['2','f']*(1+hotel.MAX_WAITED_GROUPS))
        self.assertIn('选牌页没有进展', message)

    def test_wait_for_the_chosen_card(self):
        _, actions = self.simulate([scene('unknown', (1,12), 'I'), scene('l'), scene('unknown'), scene('paid')])
        self.assertEqual(actions, ['2'])
        self.info.assert_any_call('旅馆复核', '等待礼宾卡的确认按钮亮起，第 1/12 间')

    def test_wait_for_cards_to_settle(self):
        with patch.object(hotel.hotel_cards, 'picking', new=lambda f, t: '催化剂' if f[0] == 'title' else None):
            _, actions = self.simulate([scene('title'), scene('paid')])
        self.assertEqual(actions, [])
        self.info.assert_any_call('旅馆复核', '等待催化剂选牌页稳定')

    def test_alternating_pages_have_no_stable_action(self):
        _, actions = self.simulate([scene('menu'), scene('todo_tab')]*60, count=1)
        self.assertEqual(actions, [])
        self.assertEqual(sum('等待再次确认' in text for text in self.told('旅馆复核')), 1)

    def test_choice_timeout_when_only_the_card_action_is_readable(self):
        message, actions = self.simulate([scene('unknown', (1,12), 'I'), scene('l'), scene('lc')] + [scene('l')]*90)
        self.assertEqual(actions, ['2','f']+['2']*4)
        self.assertEqual(len(self.logs), 1)
        self.assertIn('选牌页没有进展', message)
        self.assertFalse(self.shown)

    def test_catalyst_second_group_not_swallowed_or_replayed(self):
        _, act = self.simulate([scene('start',(5,9),'I')] + [scene(k) for k in (
            'c','cc','cc','unknown','c','cc','c2','cc2','c','cc','c2','cc2','paid')])
        self.assertEqual(act, ['f'] + ['2','f']*2)

    def test_one_changed_card_requires_known_names_on_both_pages(self):
        r = HotelProgress()
        first = ('绿铜矿','猫眼晶','发烟硫')
        second = ('蛇石灰','猫眼晶','发烟硫')
        unknown = ('蛇石粉','猫眼晶','发烟硫')
        r.buff_groups['催化剂'] = [first]
        self.assertTrue(r.new_buff_group('催化剂', second, True))
        self.assertFalse(r.new_buff_group('催化剂', second))
        self.assertFalse(r.new_buff_group('催化剂', unknown, True))
        self.assertFalse(r.new_buff_group('催化剂', ('蛇石灰','发烟硫','发烟硫'), True))
        r.buff_groups['催化剂'] = [unknown]
        self.assertFalse(r.new_buff_group('催化剂', first, True))

    def test_buff_groups_reject_reorder_single_title_change_or_unreadable(self):
        r = HotelProgress()
        r.buff_groups['礼宾卡'] = [('甲','乙','丙')]
        self.assertFalse(r.new_buff_group('礼宾卡',('丙','甲','乙')))
        self.assertFalse(r.new_buff_group('礼宾卡',('甲','乙','丁')))
        self.assertFalse(r.new_buff_group('礼宾卡', None))
        self.assertFalse(r.new_buff_group('催化剂',('丙','丁','戊')))
        self.assertTrue(r.new_buff_group('礼宾卡',('丙','丁','戊')))
        r.buff_groups['礼宾卡'].append(None)
        self.assertFalse(r.new_buff_group('礼宾卡',('丁','戊','己')))

    def test_two_distinct_courtesy_sets_in_one_room(self):
        _, act = self.simulate([scene('start',(5,9),'I')] + [
            scene(k) for k in ('l','lc','lc','unknown','l','lc','l2','lc2','l2','lc2','paid')])
        self.assertEqual(act, ['f']+['2','f']*2)

    def test_second_buff_group_not_blocked_when_first_group_has_unknown_catalog_card(self):
        raw_one = ('未知新卡甲', '未知新卡乙', '未知新卡丙')
        raw_two = ('地窖新酒', '锋利的兵刃', '须臾繁华')
        raw_seq = iter([raw_one, raw_one, raw_one, raw_two, raw_two])
        scenes = [scene('start', (5, 12), 'I')] + [
            scene(k) for k in ('l', 'lc', 'lc', 'unknown', 'l', 'lc', 'l2', 'lc2', 'l2', 'lc2', 'paid')
        ]
        orig_group = hotel.hotel_cards.group_names

        def fake_group(frame, task, kind):
            names = orig_group(frame, task, kind)
            return None if names == ('甲', '乙', '丙') else names

        with patch.object(hotel.hotel_cards, 'group_names', side_effect=fake_group), \
                patch.object(hotel.hotel_cards, 'card_names', side_effect=lambda *_a: next(raw_seq, raw_two)):
            _, act = self.simulate(scenes)
        self.assertEqual(act, ['f'] + ['2', 'f'] * 2)

    def test_reward_line_alone_does_not_mark_elite_room_won_without_combat(self):
        receipt = hotel.HotelRound()
        scenes = [scene('reward_only', (5, 12), 'I'), scene('reward_only', (5, 12), 'I'), scene('paid', (5, 12), 'I')]
        strict_calls = []

        def prompt_fn(f, *a, allow_reward_line=False, **kw):
            if not allow_reward_line and f[0] == 'reward_only':
                strict_calls.append(f[1])
            return allow_reward_line and f[0] == 'reward_only'

        with patch.object(hotel.hotel_special, 'reward_hud_visible', side_effect=lambda f, *a: f[0] == 'reward_only'), \
                patch.object(hotel.hotel_special, 'checkout_prompt', return_value=False):
            _, act = self.simulate(scenes, count=3, receipt=receipt, prompt_fn=prompt_fn)
        self.assertGreaterEqual(len(strict_calls), 2)
        self.assertNotIn('combat', act)
        self.assertNotIn((5, 12), receipt.won)

    def test_todo_entry_coordinates_allow_jitter_but_not_another_target(self):
        for label in ('打开待办事项', '切换希尔伯特旅馆页签', '点击希尔伯特旅馆卡片'):
            def item(x, y, name=label):
                return None, None, (name, (x, y)), None
            self.assertTrue(hotel._same_step(item(574, 526), item(578, 522)))
            self.assertFalse(hotel._same_step(item(574, 526), item(574, 620)))

    def test_todo_entry_full_path_slow_loading_blackscreen_and_no_duplicate_inputs(self):
        """完整待办事项路线：慢加载/黑屏/传送落地延迟出F/过场动画期间绝不重复点击卡片、连按F或重开菜单。"""
        scenes = (
            [scene('home')] * 6
            + [scene('menu')] * 4
            + [scene('todo_tab')] * 4
            + [scene('todo_card')] * 4
            + [scene('unknown')] * 320
            + [scene('home')] * 12
            + [scene('wagon')] * 4
            + [scene('unknown')] * 320
            + [scene('home')] * 5
            + [scene('lobby')] * 4
            + [scene('tier')] * 4
            + [scene('register')] * 4
            + [scene('paid')] * 4
        )
        msg, actions = self.simulate(scenes, count=1)
        self.assertIn('非免费', msg)
        self.assertEqual(actions, [
            'esc',
            'hotel_打开待办事项',
            'hotel_切换希尔伯特旅馆页签',
            'hotel_点击希尔伯特旅馆卡片',
            'f',
            'hotel_选择辉煌岁月层级',
            'hotel_选择难度I',
            'hotel_登记入住难度I',
        ])
        self.assertFalse(any(isinstance(a, tuple) and a[0] == 'scroll' for a in actions))

    def test_starts_from_any_page_by_closing_it_first(self):
        """停在地图、背包这些页面上启动：等一会儿还没有下一步就按 Esc 退一层，一层套一层也退得完。"""
        way = ['menu', 'todo_tab', 'todo_card', 'unknown', 'wagon', 'unknown', 'lobby', 'tier', 'register', 'paid']
        tail = ['hotel_打开待办事项', 'hotel_切换希尔伯特旅馆页签', 'hotel_点击希尔伯特旅馆卡片', 'f',
                'hotel_选择辉煌岁月层级', 'hotel_选择难度I', 'hotel_登记入住难度I']
        def run(kinds, **kw):
            with patch.object(hotel.hotel_entry, 'page_open', side_effect=lambda f,*a: f[0].startswith('page')):
                return self.simulate([frame for kind, n in kinds for frame in [scene(kind)]*n], count=1, **kw)
        for name, pages in (('一层', [('page',17)]), ('两层', [('page',17), ('page2',17)]),
                            ('中间黑一下', [('page',17), ('unknown',5), ('page2',17)])):
            with self.subTest(name):
                closing = sum(kind != 'unknown' for kind, _ in pages)
                _, actions = run(pages + [('home',6)] + [(kind,6) for kind in way])
                self.assertEqual(actions, ['esc']*closing + ['esc'] + tail)
        with self.subTest('点开后先出来「✕」、字还没出来'):
            _, actions = run([('home',6), ('menu',6), ('page',8)] + [(kind,6) for kind in way[1:]])
            self.assertEqual(actions, ['esc'] + tail)
        with self.subTest('点错页面，退回来重新走'):
            _, actions = run([('home',6), ('menu',6), ('page',17), ('home',6)] + [(kind,6) for kind in way])
            self.assertEqual(actions, ['esc', tail[0], 'esc', 'esc'] + tail)
        with self.subTest('退不掉'):
            message, actions = run([('page',900)])
            self.assertEqual(actions, ['esc']*hotel.MAX_PAGES)
            self.assertIn('未确认旅馆下一步', message)
        with self.subTest('什么都没认出来'):
            message, actions = run([('unknown',5)])
            self.assertEqual((message, actions), ('没有认出现在停在哪个画面，去不了旅馆，已停止。请回到大世界再启动。', []))
        with self.subTest('传送途中不按'):
            _, actions = run([('todo_card',6), ('page',60)])
            self.assertEqual(actions, ['hotel_点击希尔伯特旅馆卡片'])

    def test_highest_tier_setting_carries_on_with_the_round_she_is_in(self):
        """设成「最高」时在房间里启动：看不到解锁到哪档，连续两次读到同一难度就接着打；读不出来才停。"""
        highest = {hotel.hotel_difficulty.MODE:'最高'}
        door, dark = scene('door',(3,12),'III'), scene('door',(3,12))
        for name, seen, moves in (('直接接上', [door]*6, True), ('中间漏读一次', [door, dark]+[door]*5, True),
                                  ('一直读不出难度', [dark]*3, False)):
            with self.subTest(name):
                message, actions = self.simulate(seen + ([scene('battle',(4,12),'III')]*3 if moves else []),
                                                 count=1, config=highest)
                self.assertEqual(actions[:1], ['w'] if moves else [])
                if not moves:
                    self.assertIn('房间内无法核实最高已解锁档', message)
        with (self.subTest('先关掉暂停页'),
              patch.object(hotel.hotel_special, 'pause_save_action', side_effect=lambda f,*a: f[0] == 'pause')):
            _, actions = self.simulate([scene('pause')]*4 + [scene('unknown')]*2 + [door]*6 + [scene('paid')]*3,
                                       count=1, config=highest)
            self.assertEqual(actions, ['esc', 'w'])
            _, actions = self.simulate([scene('pause')]*200, count=1, config=highest)
            self.assertEqual(actions, ['esc']*4)

    def test_todo_entry_mid_route_takeover_from_any_stage(self):
        """支持从待办事项新路线任意中间页面启动接手，直达旅馆大厅并接回主线登记流程。"""
        tail = ['hotel_选择辉煌岁月层级', 'hotel_选择难度I', 'hotel_登记入住难度I']
        cases = [
            ('menu', ['hotel_打开待办事项', 'hotel_切换希尔伯特旅馆页签', 'hotel_点击希尔伯特旅馆卡片', 'f', *tail]),
            ('todo_tab', ['hotel_切换希尔伯特旅馆页签', 'hotel_点击希尔伯特旅馆卡片', 'f', *tail]),
            ('todo_card', ['hotel_点击希尔伯特旅馆卡片', 'f', *tail]),
            ('wagon', ['f', *tail]),
            ('lobby', tail),
        ]
        order = ['menu', 'todo_tab', 'todo_card', 'unknown', 'wagon', 'unknown', 'lobby', 'tier', 'register', 'paid']
        for start_stage, expected_actions in cases:
            with self.subTest(start_stage=start_stage):
                idx = order.index(start_stage)
                seq = [scene(s) for s in order[idx:]]
                msg, actions = self.simulate(seq, count=6)
                self.assertIn('非免费', msg)
                self.assertEqual(actions, expected_actions)

    def test_todo_entry_bounded_retries_and_no_repeat_after_leaving_page(self):
        """普通导航卡在原页最多重试3次（共4次）；离开卡片/马车进入过渡后绝不再重复点击或按F。"""
        _, actions_tab = self.simulate([scene('todo_tab')] * 260, count=1)
        self.assertEqual(actions_tab, ['hotel_切换希尔伯特旅馆页签'] * 4)

        # 点击卡片后直接黑屏超时 -> 仅点 1 次，文案准确提示“未重复点击”。
        msg_card_once, actions_card_once = self.simulate([scene('todo_card')] * 4, count=1)
        self.assertEqual(actions_card_once, ['hotel_点击希尔伯特旅馆卡片'])
        self.assertIn('未重复点击', msg_card_once)

        # 点击卡片已进入黑屏过渡，即使黑屏后偶发再闪回待办卡片也不重复点击
        _, actions_card = self.simulate(
            [scene('todo_card')] * 4 + [scene('unknown')] * 60 + [scene('todo_card')] * 60 + [scene('register')] * 4 + [scene('paid')] * 3,
            count=1,
        )
        self.assertEqual(actions_card.count('hotel_点击希尔伯特旅馆卡片'), 1)

        # 马车按 F 已进入黑屏过场，即使偶发再闪回马车提示也不重复按 F；单次按 F 超时提示“未重复按键”。
        msg_wagon_once, actions_wagon_once = self.simulate([scene('wagon')] * 6, count=1)  # 头两张用来先查简化模式
        self.assertEqual(actions_wagon_once, ['f'])
        self.assertIn('未重复按键', msg_wagon_once)

        # 马车持续未响应发生重试后超时 -> 最多 1+3=4 次，文案如实体现重试且不得显示“未重复按键”。
        msg_wagon_retry, actions_wagon_retry = self.simulate([scene('wagon')] * 650, count=1)
        self.assertEqual(actions_wagon_retry, ['f'] * 4)
        self.assertEqual(self.told('旅馆复核').count('等待「进入希尔伯特旅馆」后的画面变化'), 1)
        self.assertIn('重试 3/3', msg_wagon_retry)
        self.assertNotIn('未重复按键', msg_wagon_retry)

    def test_weekly_window_on_entering_is_closed_before_the_lobby(self):
        """每周第一次进大厅自己弹出「每周报酬」，后面大厅的字仍读得到（weekly 就按大厅给动作）。"""
        close, lobby = 'hotel_关闭每周报酬', 'hotel_选择辉煌岁月层级'
        action = hotel.hotel_entry.entry_action
        with patch.object(hotel.hotel_free, 'can_close', side_effect=lambda f, task, kind: f[0] == 'weekly'), \
             patch.object(hotel.hotel_entry, 'entry_action', side_effect=lambda f, *a: action(
                 scene('lobby') if f[0] == 'weekly' else f, *a)):
            after = [scene('lobby'), scene('register'), scene('paid')]
            _, actions = self.simulate([scene('wagon'), scene('unknown'), scene('weekly'), *after])
            self.assertEqual(actions[:3], ['f', close, lobby])
            _, actions = self.simulate([scene('weekly')]*12+after)      # 直接在弹窗上启动，头一下没点上
            self.assertGreater(actions.count(close), 1)
            self.assertEqual(actions[actions.count(close)], lobby)
            _, actions = self.simulate([scene('weekly')]*400)
            self.assertEqual(actions, [close]*4)

    def test_todo_entry_alternating_card_and_tab_cannot_bypass_retry_limit_or_refresh_timeout(self):
        """离线复现 ['todo_card', 'todo_tab'] * 8 交替识别：不回切页签、不绕过重试上限、不无限续期超时、文案不误报未重复点击。"""
        msg, actions = self.simulate([scene(k) for k in ['todo_card', 'todo_tab'] * 8], count=5)
        self.assertEqual(actions.count('hotel_切换希尔伯特旅馆页签'), 0)
        self.assertLessEqual(actions.count('hotel_点击希尔伯特旅馆卡片'), 2)
        self.assertGreaterEqual(actions.count('hotel_点击希尔伯特旅馆卡片'), 1)
        if actions.count('hotel_点击希尔伯特旅馆卡片') > 1:
            self.assertNotIn('未重复点击', msg)
            self.assertIn('重试', msg)

        # 超长持续交替也不得突破 1+3=4 次上限，且 75 秒内正常超时停机。
        msg_long, actions_long = self.simulate([scene(k) for k in ['todo_card', 'todo_tab'] * 80], count=5)
        self.assertEqual(actions_long.count('hotel_切换希尔伯特旅馆页签'), 0)
        self.assertEqual(actions_long.count('hotel_点击希尔伯特旅馆卡片'), 4)
        self.assertIn('重试 3/3', msg_long)
        self.assertNotIn('未重复点击', msg_long)

        # 前置阶段交替（menu <-> todo_tab）同样不允许倒退或绕过重试上限。
        _, actions_pre = self.simulate([scene(k) for k in ['todo_tab', 'menu'] * 30], count=5)
        self.assertEqual(actions_pre.count('hotel_打开待办事项'), 0)
        self.assertEqual(actions_pre.count('hotel_切换希尔伯特旅馆页签'), 4)

    def test_three_rooms_and_persistent_pages_use_one_run(self):
        initial = [scene(k) for k in ('home','menu','todo_tab','todo_card','wagon','lobby','tier','register')]
        for total in (10,12,15):
            with self.subTest(total=total):
                seen = initial+[scene('start',(1,total),'I'),scene('battle'),scene('battle'),
                                *[scene(k) for k in ('c','cc','cc','l','lc','lc')],
                                scene('door',(1,total),'I'),
                                # Incoming HUD was hidden in the supplied capture.
                                scene('battle'),scene('battle'),scene('c'),scene('cc'),
                                scene('door',(2,total),'I'),scene('battle'),scene('door',(3,total),'I'),
                                scene('paid')]
                message, actions = self.simulate(seen)
                self.assertEqual(actions.count('combat'),3)
                selected = [i for i, name in enumerate(actions) if name == '2']
                self.assertEqual(len(selected), 3)               # 催化剂两次、礼宾卡一次，都按牌下面的数字键
                self.assertTrue(all(actions[i+1] == 'f' for i in selected))
                self.assertEqual(actions.count('hotel_登记入住难度I'),1)
                self.assertIn('非免费',message)

    def test_start_device_is_walked_to_and_used(self):
        far, near = scene('far',(8,12),'I'), scene('start',(8,12),'I')
        with patch.object(self, 'near', {hotel.START: ('start',)}), \
             patch.object(hotel.hotel_entry, 'start_waiting', side_effect=lambda f,*a: f[0] == 'far'):
            _, actions = self.simulate([far, near, scene('battle'), scene('paid')])
            self.assertEqual(actions, [('to', hotel.START), 'f', 'combat'])
            _, actions = self.simulate([far, near, far, near, near, near, near, scene('battle'), scene('paid')])
            self.assertEqual(actions, [('to', hotel.START), 'f', 'f', 'combat'])      # 没按上，F 提示还在就再按
            msg, actions = self.simulate([far]*60)
            self.assertEqual(actions[:2], [('to', hotel.START), 'esc'])               # 走不到就存好进度重进
            self.assertIn('停止', msg)

    def test_stop_says_why_the_hourglass_was_not_reached(self):
        far, near = scene('far',(12,12),'I'), scene('start',(12,12),'I')
        with patch.object(hotel.hotel_entry, 'start_waiting', side_effect=lambda f,*a: f[0] == 'far'), \
             patch.object(hotel.hotel_special, 'pause_save_action', return_value=None), \
             patch.object(hotel, 'FIGHT_WAIT', 0.), patch.object(hotel.DoorWait, 'begin_reentry', return_value=None):   # 已经重进过一次
            message, _ = self.simulate([far]*60)
            self.assertIn('没有走到开启战斗的沙漏旁（走了 60 秒还没有出现 F 提示，最后在做：走向开战点），已停在本局', message)
            with patch.object(self, 'near', {hotel.START: ('start',)}):
                message, actions = self.simulate([far, near]*8)
            self.assertIn(f'没有走到开启战斗的沙漏旁（走过 {hotel.MAX_APPROACHES} 趟都没成功），已停在本局', message)
            self.assertEqual(actions.count(('to', hotel.START)), hotel.MAX_APPROACHES)

    def test_slow_fight_is_waited_for_after_starting_it(self):
        """12-28 群友日志：按了 F，战斗画面最慢 4.8 秒才出来，这时左上角还写着要去开打。不能回头再找沙漏。"""
        far, near = scene('far',(12,12),'I'), scene('start',(12,12),'I')
        with patch.object(self, 'near', {hotel.START: ('start',)}), \
             patch.object(hotel.hotel_entry, 'start_waiting', side_effect=lambda f,*a: f[0] == 'far'):
            for first in ([far, near], [near]):                                       # 走过去按的，或一来就在沙漏旁
                _, actions = self.simulate(first+[far]*8+[scene('battle'), scene('paid')])
                self.assertGreater(self.sent_at[-1]-self.sent_at[-2], 4.8)
                self.assertEqual(actions[-2:], ['f', 'combat'])
                self.assertEqual(actions.count(('to', hotel.START)), len(first)-1)
            _, actions = self.simulate([near]+[far]*25+[near, scene('battle'), scene('paid')])
            self.assertEqual(actions[:2], ['f', ('to', hotel.START)])                 # 一直没开打才再走过去
            self.assertGreater(self.sent_at[1]-self.sent_at[0], hotel.FIGHT_WAIT)

    def test_short_start_line_counts_only_after_renewing(self):
        """12-25 实机：从门走进会自己开打的房间，头一秒也写「开启战斗」，那时去找沙漏会在打斗中退出去。"""
        near, short = scene('start',(3,12),'I'), scene('short',(3,12),'I')
        door, lost = scene('door',(3,12),'I'), scene('lost',(3,12),'I')
        with (patch.object(self, 'near', {hotel.START: ('start',)}),
              patch.object(hotel.hotel_entry, 'start_waiting', side_effect=lambda f, task, renewed=True: renewed and f[0]=='short'),
              patch.object(hotel.hotel_special, 'pause_save_action', side_effect=lambda f,*a:
                           ('保留进度',(210,898)) if f[0]=='pause' else None),
              patch.object(hotel.hotel_entry, 'renew_action', side_effect=lambda f,*a,**kw:
                           ('续订客房',(1742,988)) if f[0]=='renew' else None)):
            _, actions = self.simulate([scene('door',(2,12),'I'), short, scene('battle'), scene('paid')], count=8)
            self.assertEqual(actions, ['w','combat'])
            _, actions = self.simulate([short]*4+[near, scene('battle'), scene('paid')])       # 一启动就在沙漏旁边
            self.assertEqual(actions, [('to', hotel.START), 'f', 'combat'])
            _, actions = self.simulate([door, lost, scene('pause'), scene('renew')]+[short]*4   # 自己重进回来
                                       +[near, scene('battle'), scene('paid')])
            self.assertEqual(actions, ['w','esc','hotel_保留进度','hotel_续订客房',('to', hotel.START),'f','combat'])

    def test_middle_entry_and_last_room_are_not_success(self):
        for total in (10,12,15):
            with self.subTest(total=total):
                result, actions = self.simulate([scene('start',(total,total),'I'),scene('battle'),scene('battle')])
                self.assertEqual(actions,['f','combat'])
                self.assertIn('未核实成功结算',result)

    def test_hud_timeout_allows_one_verified_reentry_only(self):
        start = [scene('start',(3,10),'I')]*5 + [scene('battle')]*2
        recovered = [scene('unknown'), scene('battle'), scene('battle')]
        with patch.object(hotel.hotel_support, 'Support', wraps=hotel.hotel_support.Support) as support:
            _, actions = self.simulate(start + recovered*3, count=1,
                                       battle_result=hotel.hotel_fight.HUD_TIMEOUT)
        support.assert_called_once()
        self.info.assert_any_call('战斗结果', hotel.hotel_fight.HUD_TIMEOUT+'，支援技 0 次')
        self.assertEqual(actions, ['f','combat','combat'])
        _, actions = self.simulate(start + [scene('unknown'), scene('battle'), scene('paid')], count=1,
                                   battle_result=hotel.hotel_fight.HUD_TIMEOUT)
        self.assertEqual(actions, ['f','combat'])

    def test_shop_escape_once_then_wait_for_exit_prompt(self):
        room = (4,8)
        _, actions = self.simulate([scene('unknown',room,'I'), scene('shop'), scene('shop'),
                                    scene('start',room,'I'), *[scene('door',room,'I')]*4, scene('paid')])
        self.assertEqual(actions, ['esc', ('to','恢复生命值'), ('to','补给商店'), 'w'])
        msg, actions = self.simulate([scene('unknown',room,'I'), scene('shop'), scene('shop')])
        self.assertEqual(actions, ['esc'])
        self.assertIn('未重复按 Esc', msg)

    def test_shop_rechecks_before_escape_and_requires_hotel_on_resume(self):
        with patch.object(hotel.hotel_special,'hotel_shop_identity',return_value=False):
            _, actions = self.simulate([scene('shop')])
            self.assertEqual(actions, [])
        with patch.object(hotel.hotel_special,'hotel_shop_identity',return_value=True):
            _, actions = self.simulate([scene('shop'),*[scene('door',(4,8),'I')]*4,scene('paid')])
            self.assertEqual(actions,['esc', ('to','恢复生命值'), ('to','补给商店'), 'w'])
            _, actions = self.simulate([scene('shop')]*2+[scene('paid')]*2,count=1)
            self.assertEqual(actions, [])

    def test_unreadable_prompt_and_door_after_cards_still_start_a_walk(self):
        """门名压在任务栏上时提示和门都读不到。打完、选完牌，等一会儿没有别的页面，也去找门。"""
        cards = [scene('c'), scene('cc')]
        blind = [scene('blind',(1,8),'I')]*25
        _, actions = self.simulate([scene('start',(1,8),'I'), scene('battle')]+cards+blind)
        self.assertEqual(actions[:5], ['f','combat','2','f','w'])
        self.assertGreater(self.walked[0], hotel.QUIET_SECONDS)
        # 进房先选牌、还没开打的，不能去找门。
        _, actions = self.simulate([scene('unknown',(1,8),'I')]+cards+blind+[scene('paid')])
        self.assertEqual(actions, ['2','f'])

    def test_after_courtesy_supply_marker_can_replace_unreadable_prompt(self):
        with patch.object(self,'direction',side_effect=lambda f: f[0] == 'supply' and ('靠近补给门','w')):
            _, actions = self.simulate([scene('unknown',(3,8),'I'),scene('supply',(3,8),'I'),
                                        scene('l'),scene('lc'),scene('supply',(3,8),'I'), scene('paid')])
        self.assertEqual(actions,['2','f','w'])

    def check_supply_order(self, before, *first_views):
        self.near = {'恢复生命值': ('table',), '补给商店': ('desk',)}
        self.offers = {'table': '恢复生命值', 'desk': '购买'}
        inside = [scene(k,(4,8),'I') for k in first_views]
        inside += [scene(k,(4,8),'I') for k in ('supplies', 'table', 'healed', 'desk', 'shop', 'supplies') for _ in range(5)]
        _, actions = self.simulate(before + inside + [scene('paid')]*5, count=1)
        self.assertEqual(actions, ['w']*bool(before) + [('to','恢复生命值'), 'f', ('to','补给商店'), 'f', 'esc', 'w'])
        self.info.assert_any_call('旅馆补给', '看到餐桌或补给商人，先回血，再看能买什么')
        self.info.assert_any_call('旅馆复核', '核对商店货架和购买结果')
        self.info.assert_any_call('旅馆补给', '看过货架')
        *_, first, second = [n for n, room in self.room_views if room == (4,8)]
        self.assertEqual(second, first+1)

    def test_player_enters_supply_room_without_following_a_marker(self):
        # 第 3 间没跟上任何门标，玩家走进第 4 间。房号先变，再过一会儿才显示门标和餐桌上的字。
        # 门标和字也不一定同时认出来。
        for views in ((), ['lost']*5, ['lost']*3+['door'], ['supplies', 'door'], ['door', 'lost', 'supplies', 'door']):
            with self.subTest(views):
                self.check_supply_order([scene('lost',(3,8),'I')]*28, *views)

    def test_start_in_supply_room(self):
        self.check_supply_order([])

    def test_supply_door_is_not_a_supply_room(self):
        _, actions = self.simulate([scene('shop_door',(3,8),'I'), scene('paid')])
        self.assertEqual(actions, ['w'])

    def test_one_supply_sighting_is_not_enough(self):
        room = (4,8)
        _, actions = self.simulate([scene('supplies',room,'I')]*2 + [scene('door',room,'I')]*5
                                   + [scene('paid')]*3, count=1)
        self.assertEqual(actions, ['w'])
        self.assertEqual({r for _, r in self.room_views}, {room})

    def test_known_room_skips_supply_check(self):
        for kind in ('战斗门', '事件门', '精英门'):
            with self.subTest(kind), patch.object(self, 'direction', return_value=('靠近'+kind, 'w')):
                _, actions = self.simulate([scene('door',(3,8),'I'), scene('supplies',(4,8),'I'), scene('paid')])
                self.assertEqual(actions, ['w', 'w'])
                self.assertNotIn((4,8), [room for _, room in self.room_views])

    def test_no_supply_check_after_battle_or_cards(self):
        for pages, expected in ((['battle'], ['combat']), (['l','lc'], ['2','f'])):
            with self.subTest(pages):
                _, actions = self.simulate([scene('unknown',(4,8),'I'), *map(scene, pages),
                                            scene('supplies',(4,8),'I'), scene('paid')])
                self.assertEqual(actions, expected+['w'])
                self.assertEqual(self.room_views, [])

    def supply_room(self, *inside, count=5, after=1):
        """从第 3 间走补给门进第 4 间，做完补给房的事，再到第 5 间开打。"""
        def direction(frame):
            if frame[0] in ('door', 'supply'):
                return ('靠近补给门' if frame[1][0]==3 else '靠近战斗门'), 'w'
        with patch.object(self,'direction',side_effect=direction):
            _, actions = self.simulate([scene('door',(3,8),'I'), *(scene(k,(4,8) if k != 'shop' else None,'I') for k in inside),
                                        *[scene('start',(5,8),'I')]*after], count=count)
        return actions, [c.args[1] for c in self.info.call_args_list if c.args[0] == '旅馆补给']

    def test_walk_knows_whether_this_is_a_supply_room(self):
        """打过的房间里没有商人，标记挂得低的补给门也是门；从补给门进来的一定是补给房。"""
        self.supply_room(*['door']*6)
        self.assertEqual(self.supply, [None, True])
        self.simulate([scene('door',(1,10),'I'), scene('start',(2,10),'I'), scene('battle'), scene('door',(2,10),'I'),
                       scene('battle'), scene('paid')])
        self.assertEqual(self.supply, [None, False])

    def test_unknown_doorway_may_lead_into_the_supply_room(self):
        """门标认不出来、只看到门洞时，不知道是哪种门：进去以后看画面认是不是补给房。"""
        def direction(frame):
            if frame[0] in ('door', 'supplies'):
                return ('靠近门洞' if frame[1][0] == 3 else '靠近战斗门'), 'w'
        with patch.object(self,'direction',side_effect=direction):
            _, actions = self.simulate([scene('door',(3,8),'I'), *[scene('supplies',(4,8),'I')]*8, scene('start',(5,8),'I')])
        self.assertEqual(actions, ['w', ('to','恢复生命值'), ('to','补给商店'), 'w', 'f'])

    def test_supply_room_heals_and_shops_once_before_the_next_door(self):
        self.near = {'恢复生命值': ('table',), '补给商店': ('desk',)}
        self.offers = {'table': '恢复生命值', 'desk': '购买'}
        for exit_scene in ('door', 'supply'):                # 补给房里读不到选门提示、只看得到门标也一样
            with self.subTest(exit_scene):
                actions, said = self.supply_room(exit_scene, 'table', 'healed', 'desk', 'shop', exit_scene)
                self.assertEqual(actions, ['w', ('to','恢复生命值'), 'f', ('to','补给商店'), 'f', 'esc', 'w', 'f'])
                if exit_scene == 'door':
                    self.assertNotIn((4,8), [room for _, room in self.room_views])
                self.assertEqual(said[1:], ['已回血', '看过货架', '买了 1 件（玻璃人偶），离开商店：剩下的买不起或不需要'])

    def test_supply_room_goes_on_when_a_step_fails(self):
        self.offers = {'table': '恢复生命值', 'desk': '购买', 'both': '恢复生命值购买'}
        everything = {'恢复生命值': ('table',), '补给商店': ('desk', 'both')}
        table, desk, bought = ('to','恢复生命值'), ('to','补给商店'), '买了 1 件（玻璃人偶），离开商店：剩下的买不起或不需要'
        for name, near, inside, expected, note in (
                ('都没走到', {}, ['door']*6, [table, desk], '没打开商店，不买东西'),
                ('滑过头没按上，再走一次', everything, ['door','table']+['door']*3+['table','healed','desk','shop','door'],
                 [table, 'f', table, 'f', desk, 'f', 'esc'], bought),
                ('商店没打开', everything, ['door','table','healed']+['desk']*20+['door'],
                 [table, 'f']+[desk, 'f']*3, '没打开商店，不买东西'),
                ('餐桌没走到，商人那里两行提示', {'补给商店': ('both','desk')}, ['door']*2+['both']*5+['desk','shop','door'],
                 [table, desk, 'f', desk, 'f', 'esc'], bought)):
            with self.subTest(name):
                self.near = near
                actions, said = self.supply_room(*inside)
                self.assertEqual(actions, ['w', *expected, 'w', 'f'])
                self.assertEqual(said[-1], note)

    def test_leaving_the_supply_room_by_accident_is_the_next_room(self):
        actions, said = self.supply_room('door', count=4, after=3)       # 找餐桌时退过了门，画面换成下一间
        self.assertEqual(actions, ['w', ('to','恢复生命值'), 'f'])
        self.assertEqual(len(said), 1)

    def test_the_card_that_lives_on_coins_keeps_them(self):
        """先选到「挥金如土」，之后进补给房只回血、不花招待券。"""
        self.near, self.offers = {'恢复生命值': ('table',), '补给商店': ('desk',)}, {'table': '恢复生命值', 'desk': '购买'}
        real = hotel.hotel_cards.cards_action
        def direction(frame):
            if frame[0] == 'door':
                return ('靠近补给门' if frame[1][0]==3 else '靠近战斗门'), 'w'
        def picked(owner, *args):
            owner._hotel_last_choice = ('礼宾卡', 960, hotel.HOARD)
            return ()
        room, inside = (3,8), (4,8)
        with patch.object(self,'direction',side_effect=direction), \
             patch.object(hotel.hotel_strategy,'consume_selection_tags',side_effect=picked):
            _, actions = self.simulate([scene('unknown',room,'I'), scene('l'), scene('lc'), scene('l2'), scene('lc2'), scene('door',room,'I'),
                                        scene('door',inside,'I'), scene('table',inside,'I'), scene('healed',inside,'I'),
                                        scene('door',inside,'I'), scene('paid')])
        self.assertEqual(actions, ['2','f','2','f','w',('to','恢复生命值'),'f','w'])
        self.assertIn(hotel.HOARD, [c.args[1] for c in self.info.call_args_list if c.args[0] == '旅馆补给'][-1])

    def test_stale_picture_around_starting_the_fight(self):
        """按开打之前、按完等战斗画面时画面停了一下：重新确认，F 只按一次，也不回头找沙漏。"""
        far, near = scene('far',(12,12),'I'), scene('start',(12,12),'I')
        with (patch('src.resolution.normalize_frame', new=tuple), patch.object(self, 'near', {hotel.START: ('start',)}),
              patch.object(hotel.hotel_entry, 'start_waiting', side_effect=lambda f, *a: f[0] == 'far')):
            for stale in range(1, 46):
                pressed = []

                def story():
                    while 'f' not in pressed:
                        yield near
                    yield from [far]*40+[scene('battle')]*5+[scene('paid')]*5
                with self.subTest(stale=stale):
                    _, actions = self.simulate(story(), count=1, on_input=pressed.append,
                                               stamp=lambda _, n: n-1 if n == stale else n)
                    self.assertEqual(actions, ['f', 'combat'])
            _, actions = self.simulate([near, near]+[far]*8+[scene('battle'), scene('paid')], count=1,
                                       stamp=lambda _, n: n-1 if n == 2 else n)
            self.assertNotIn('f', actions)              # 停顿前后各看到一张提示，不算连着两张

    def test_stale_picture_after_checkout_still_completes_the_round(self):
        special = hotel.hotel_special
        receipt = hotel.HotelRound()
        outside = []

        def stamp(page, n):
            if page == 'register':
                outside.append(n)
                if len(outside) == 2:
                    return n-1
            return n

        with (patch('src.resolution.normalize_frame', new=tuple),
              patch.object(special, 'checkout_action', new=lambda f, t: ('退房离店', 'f') if f[0]=='check' else None),
              patch.object(special, 'summary_exit', new=lambda f, *a: special.SUMMARY_EXIT if f[0]=='end' else None)):
            _, actions = self.simulate([scene('unknown', (8,8), 'I'), scene('battle'), scene('check', (8,8), 'I'),
                                        scene('end'), scene('register')], receipt=receipt, stamp=stamp)
        self.assertEqual(actions, ['combat', 'f', 'hotel_退出退房结算'])
        self.assertTrue(receipt.complete)
        self.assertEqual(len(outside), 4)  # 回来一帧、停顿、重新确认两帧

    def test_stale_picture_at_last_check_cancels_checkout(self):
        special = hotel.hotel_special
        for stale in (3, 4):
            with self.subTest(stale=stale), patch('src.resolution.normalize_frame', new=tuple), patch.object(
                    special, 'summary_exit', new=lambda f, *a: special.SUMMARY_EXIT if f[0]=='end' else None):
                _, actions = self.simulate([scene('end')]*(stale+1) + [scene('paid')]*4, count=1,
                                           stamp=lambda _, n: n-1 if n == stale else n)
                self.assertEqual(actions, [])

    def test_slow_load_on_entry_and_checkout(self):
        special = hotel.hotel_special
        wait = [scene('loading')]*200  # 每组 5 帧，共 100 秒
        with (patch.object(hotel, 'loading_percent', new=lambda f, _: '65%' if f[0] == 'loading' else None),
              patch.object(special, 'summary_exit', new=lambda f, *a: special.SUMMARY_EXIT if f[0]=='end' else None)):
            _, actions = self.simulate([scene('todo_card'), *wait, scene('wagon'), *wait, scene('paid')])
            self.assertEqual(actions, ['hotel_点击希尔伯特旅馆卡片', 'f'])
            receipt = hotel.HotelRound()
            _, actions = self.simulate([scene('end'), *wait, scene('register')], receipt=receipt)
            self.assertTrue(receipt.left)
            self.assertEqual(actions, ['hotel_退出退房结算'])

    def test_loading_then_the_same_page_never_retries(self):
        special = hotel.hotel_special
        with (patch.object(hotel, 'loading_percent', new=lambda f, _: '65%' if f[0] == 'loading' else None),
              patch.object(special, 'summary_exit', new=lambda f, *a: special.SUMMARY_EXIT if f[0]=='end' else None)):
            for page, action in (('todo_card', 'hotel_点击希尔伯特旅馆卡片'), ('wagon', 'f'),
                                 ('register', 'hotel_登记入住难度I'), ('end', 'hotel_退出退房结算')):
                with self.subTest(page=page):
                    _, actions = self.simulate([*[scene(page)]*2, *[scene('loading')]*20, *[scene(page)]*15])
                    self.assertEqual(actions, [action])

    def test_reentry_waits_separately_for_save_and_renewal(self):
        wait = [scene('loading')]*950
        with patch.object(hotel, 'loading_percent', new=lambda f, _: '65%' if f[0] == 'loading' else None):
            _, actions = self.reenter([scene('pause')]*4 + wait + [scene('pause')]*4 +
                                      [scene('renew')]*4 + wait + [scene('renew')]*4)
        self.assertEqual(actions, ['w', 'esc', 'hotel_保留进度', 'hotel_续订客房', 'w'])

    def test_checkout_after_boss_only_once_then_stop(self):
        special = hotel.hotel_special
        def decide(frame,task):
            return {'far':('走向退房离店','checkout_walk'),'check':('退房离店','f')}.get(frame[0])
        self.near = {'退房离店': ('check',)}
        with patch.object(special,'checkout_action',side_effect=decide), \
             patch.object(special,'summary_exit',side_effect=lambda f,*a:special.SUMMARY_EXIT if f[0]=='end' else None):
            result,actions=self.simulate([scene('unknown',(8,8),'I'),scene('battle'),
                scene('far',(8,8),'I'),scene('check',(8,8),'I'),scene('check',(8,8),'I'),
                scene('end'),scene('register')])
            self.assertEqual(actions,['combat',('to','退房离店'),'f','hotel_退出退房结算'])
            self.assertIn('退出',result)
            _,actions=self.simulate([scene('check',(7,8),'I'),scene('paid')])
            self.assertEqual(actions,[])
            result,actions=self.simulate([scene('unknown',(8,8),'I'),scene('battle')]+[scene('far',(8,8),'I')]*4)
            self.assertIn('没有走到退房离店旁（走了 60 秒还没有出现 F 提示，最后在做：走向退房离店），已停在末房',result)
            self.assertEqual(actions,['combat',('to','退房离店')])

    @staticmethod
    def at_event():
        """phone：手边有「开启事件」的提示；far：任务还在，提示不在手边。"""
        special = hotel.hotel_special
        return patch.object(special,'event_target',side_effect=lambda f,t: {
            'phone':special.EVENT_START, 'far':('走向随机事件','event')}.get(f[0]))

    def test_phone_to_souvenir_then_boss_door(self):
        special = hotel.hotel_special
        near = {hotel.EVENT: ('phone',)}
        lines = ['接听','午餐介绍','显示套餐选项','食肉者狂欢','答复','备餐','用餐']
        def dialogue(frame,*args,**kw):
            if frame[0] in lines:
                return '电话对白·'+frame[0], (1430,521) if frame[0]=='食肉者狂欢' else (960,1004)
        for far in ([], [scene('far',(7,8),'I')]):       # 提示就在手边直接按，不在就走过去按
            with patch.object(self,'near',near), self.at_event(), patch.object(special,'phone_dialogue',side_effect=dialogue):
                _,actions = self.simulate(far+[scene('phone',(7,8),'I')]+
                    [scene(k) for k in lines+['souvenir','souvenir_ok']]+
                    [scene('door',(7,8),'I'),scene('paid',(8,8),'I')])
            self.assertEqual(actions,[('to',hotel.EVENT)]*len(far)+['f']+
                             ['hotel_电话对白·'+k for k in lines]+['1','f','w'])

    def test_phone_retries_the_same_question_or_choice_at_most_three_times(self):
        points = {'显示套餐选项': (960,1004), '食肉者狂欢': (1430,521)}
        def dialogue(frame, *args, **kwargs):
            if frame[0] in points:
                return '电话对白·' + frame[0], points[frame[0]]
        with self.at_event(), patch.object(hotel.hotel_special, 'phone_dialogue', new=dialogue):
            for name in points:
                for pages, clicks in ((6, 2), (30, 4)):
                    with self.subTest(name=name, pages=pages):
                        _, actions = self.simulate([scene('phone',(7,8),'I')] + [scene(name)]*pages + [scene('paid')])
                        self.assertEqual(actions, ['f'] + ['hotel_电话对白·' + name]*clicks)
                        for prev, now in zip(self.sent_at[1:], self.sent_at[2:]):
                            self.assertGreaterEqual(now - prev, 2.)

    def test_a_lost_key_at_the_phone_is_pressed_again_until_the_talk_starts(self):
        special = hotel.hotel_special
        to = 'to', hotel.EVENT
        with patch.object(self,'near',{hotel.EVENT: ('phone',)}), self.at_event(), \
             patch.object(special,'phone_dialogue',side_effect=lambda f,*a,**kw:
                          ('电话对白·接听',(960,1004)) if f[0]=='talk' else None):
            for pages, expected in ((['phone']*6+['talk'], ['f','f','hotel_电话对白·接听']), (['phone']*30, ['f']*4),
                                    (['phone','talk']+['phone']*6, ['f','hotel_电话对白·接听']),
                                    (['far']+['phone']*6+['talk'], [to,'f','f','hotel_电话对白·接听']),
                                    (['phone']+['far']*6, ['f'])):          # 看不到标记就不走：对白可能正要出来
                with self.subTest(pages=pages):
                    _, actions = self.simulate([scene(k,(7,8),'I') for k in pages]+[scene('paid',(7,8),'I')])
                    self.assertEqual(actions, expected)

    def test_walks_to_the_event_again_after_sliding_past(self):
        """按下去时人已经滑过了头：提示没了，标记还在，就再走一趟。对白开始以后不再走。"""
        special, to = hotel.hotel_special, ('to', hotel.EVENT)
        mark = lambda f: hotel.EVENT if f[0]=='far' else None
        with patch.object(self,'near',{hotel.EVENT: ('phone',)}), patch.object(self,'event_mark',mark), self.at_event(), \
             patch.object(special,'phone_dialogue',side_effect=lambda f,*a,**kw:
                          ('电话对白·接听',(960,1004)) if f[0]=='talk' else None):
            for pages, expected in ((['far','phone']+['far']*3+['phone','talk'], [to,'f',to,'f','hotel_电话对白·接听']),
                                    (['far','phone','talk']+['far']*6, [to,'f','hotel_电话对白·接听'])):
                with self.subTest(pages=pages):
                    _, actions = self.simulate([scene(k,(7,8),'I') for k in pages]+[scene('paid',(7,8),'I')])
                    self.assertEqual(actions, expected)

    def test_event_out_of_reach_reenters_once(self):
        with self.at_event(), patch.object(hotel.hotel_special,'pause_save_action',return_value=None):
            _, actions = self.simulate([scene('far',(7,8),'I')]*9)
        self.assertEqual(actions[:2], [('to',hotel.EVENT),'esc'])
        self.info.assert_any_call('旅馆重进', '没有走到随机事件旁，准备保留进度并续订重进（第 1/1 次）')

    def test_event_option_is_picked_although_its_text_box_wobbles(self):
        """选项按认出的文字定位，每次差一两个像素也算同一项；选完玩家自己说的那句照常推进。"""
        special = hotel.hotel_special
        wobble = itertools.cycle((0, 2, -1, 3))
        def dialogue(frame, task, room, *, begun=False):
            if frame[0] == 'option':
                shift = next(wobble)
                return '事件选项·躲在窗帘后', (1430+shift, 521-shift)
            if frame[0] == 'mine' and begun:
                return '事件对白·推进(某位侦探)', (960, 1004)
        with patch.object(special,'event_target',side_effect=lambda f,t:
                          ('电话开启随机事件','f') if f[0]=='phone' else None), \
             patch.object(special,'blank_overlay_action',side_effect=lambda f,t:
                          special.BLANK_CONTINUE if f[0]=='gained' else None), \
             patch.object(special,'phone_dialogue',side_effect=dialogue):
            _, actions = self.simulate([scene('phone',(3,12),'I'), scene('option'), scene('mine'), scene('gained'),
                                        scene('door',(3,12),'I'), scene('paid',(4,12),'I')])
        self.assertEqual(actions, ['f', 'hotel_事件选项·躲在窗帘后', 'hotel_事件对白·推进(某位侦探)',
                                   'hotel_点击空白处关闭', 'w'])
        self.assertFalse([c for c in self.info.call_args_list if '页面或目标发生变化' in str(c)])

    def test_dismiss_event_buff_once_only_after_our_confirmation(self):
        special = hotel.hotel_special
        with patch.object(special,'event_target',side_effect=lambda f,t:
                          ('电话开启随机事件','f') if f[0]=='phone' else None), \
             patch.object(special,'event_continue',side_effect=lambda f,t,**kw:
                          special.EVENT_CONTINUE if f[0]=='overlay' else None):
            scenes = [scene('souvenir'),scene('souvenir_ok')]+[scene('overlay')]*6+[scene('paid')]
            _,actions=self.simulate([scene('phone',(7,8),'I')]+scenes)
            self.assertEqual(actions,['f','1','f','hotel_关闭事件增益展示'])
            _,actions=self.simulate([scene('unknown',(7,8),'I')]+scenes)
            self.assertEqual(actions,['1','f'])

    def test_souvenir_without_our_selection_is_not_confirmed(self):
        _, actions = self.simulate([scene('start',(3,10),'I'), scene('battle'),
                                    scene('souvenir_ok'), scene('paid')])
        self.assertEqual(actions, ['f','combat'])

    def test_souvenir_animation_does_not_repeat_or_confirm_paid_dialog(self):
        msg, actions = self.simulate([scene('start',(3,10),'I'), scene('battle'),
                                      scene('souvenir'), scene('souvenir_ok'), scene('souvenir_flying'),
                                      scene('paid')])
        self.assertEqual(actions, ['f','combat','1','f'])
        self.assertIn('非免费',msg)

    def test_fight_starts_on_icons_alone_without_reading_any_text(self):
        """目标行一换成击败敌人就只等倒计时，倒计时一出来就开打，中间不读房号、提示和菜单文字。"""
        read = []
        note = lambda name, real: lambda f, *a, **kw: read.append((name, f[0])) or real(f)
        start, soon, battle = scene('start', (3,10), 'I'), scene('soon', (3,10), 'I'), scene('battle', (3,10), 'I')
        real = hotel.hotel_door.room_evidence
        with patch.object(hotel, '_read', side_effect=lambda f, *a, **kw: read.append(('文字', f[0])) or []):
            msg, actions = self.simulate([start]*6 + [soon]*20 + [battle]*2 + [soon]*3 + [scene('paid')]*2, count=1,
                                         evidence=note('房号', lambda f: f[1:]))
        self.assertEqual(actions, ['f', 'combat'])
        self.assertIn('非免费', msg)
        self.assertFalse([kind for name, kind in read if kind == 'battle'])
        self.assertEqual([kind for name, kind in read if kind == 'soon' and name == '房号'], ['soon']*3)  # 只在打完以后
        self.assertIs(hotel.hotel_door.room_evidence, real)

    def test_icon_without_a_clock_does_not_block_the_flow_forever(self):
        msg, actions = self.simulate([scene('start',(3,10),'I')]*6 + [scene('soon',(3,10),'I')]*400, count=1)
        self.assertEqual(actions[:2], ['f', 'esc'])                # 存好进度重进一次，那页没出来才停
        self.assertIn('停止', msg)

    def test_one_easy_read_then_missing_difficulty_does_not_authorize_entry(self):
        _,actions = self.simulate([scene('start',(2,10),'I')]+[scene('start',(2,10))]*5
                                  +[scene('battle')]*5, count=1)
        self.assertEqual(actions, [])

    def test_room_mismatch_or_wrong_tier_no_input(self):
        result, actions = self.simulate([scene('start',(1,15),'III')])
        self.assertEqual(actions,[])
        self.assertIn('难度 I',result)
        for bad in ((4,12),(2,15),(1,15)):
            msg, act = self.simulate([scene('door',(2,12),'I'),scene('start',bad,'I')])
            self.assertEqual(act, ['w'])
            self.assertIn('房号',msg)
            # 一进门就开打时先打，打完读到的房号对不上再停
            msg, act = self.simulate([scene('door',(2,12),'I'),scene('battle'),scene('start',bad,'I')])
            self.assertEqual(act, ['w','combat'])
            self.assertIn('房号',msg)

    def rooms(self):
        return [args[1] for args, _ in self.info.call_args_list if args[0] == '旅馆房间']

    def reenter(self, pages):
        door, lost = scene('door',(2,12),'I'), scene('lost',(2,12),'I')
        return self.renew([door]*5+[lost]*5+pages+[door]*5+[lost]*9)

    def renew(self, frames, **kw):
        with (patch.object(hotel.hotel_special, 'pause_save_action', new=lambda f, task:
                           ('保留进度',(210,898)) if f[0]=='pause' else None),
              patch.object(hotel.hotel_entry, 'renew_action', new=lambda f, task, *, expected:
                           ('续订客房',(1742,988)) if f[0]=='renew' else None)):
            return self.simulate(frames, count=1, **kw)

    def renew_after_first_room_cards(self, after, receipt):
        def names(frame, task, kind):
            first = '蛇石灰' if frame[0].endswith('2') else '绿铜矿'
            return first, '猫眼晶', '发烟硫'

        before = [scene('start',(1,12),'I'), scene('battle'),
                  scene('c'), scene('cc'), scene('unknown'), scene('c2'), scene('cc2'),
                  scene('door',(1,12),'I'), scene('lost',(1,12),'I'), scene('pause'), scene('renew')]
        frames = [page for page in before for _ in range(5)]
        return self.renew(frames+after+[scene('paid')]*3, card_names=names, receipt=receipt)

    def test_one_changed_card_then_renew_in_next_room(self):
        receipt = hotel.HotelRound()
        after = [scene('start',(2,12),'I')]*6+[scene('battle')]*5+[scene('c')]*5+[scene('cc')]*5
        msg, actions = self.renew_after_first_room_cards(after, receipt)
        self.assertEqual(actions, ['f','combat','2','f','2','f','w','esc','hotel_保留进度','hotel_续订客房',
                                   'f','combat','2','f'])
        self.assertEqual(self.rooms(), ['1/12','2/12'])
        self.assertFalse(receipt.won or receipt.claimed)
        self.assertIn('非免费', msg)

    def test_renew_in_same_room_skips_its_old_card_group(self):
        receipt = hotel.HotelRound()
        door = scene('door',(1,12),'I')
        after = [door]+[scene('c')]*5+[door]*5+[scene('start',(2,12),'I')]*6
        msg, actions = self.renew_after_first_room_cards(after, receipt)
        self.assertEqual(actions, ['f','combat','2','f','2','f','w','esc','hotel_保留进度','hotel_续订客房','w','f'])
        self.assertTrue(any('暂不重复选择' in line for line in self.logs))
        self.assertEqual(self.rooms(), ['1/12','2/12'])
        self.assertFalse(receipt.won or receipt.claimed)
        self.assertIn('非免费', msg)

    def test_renew_in_old_or_next_room_starts_the_fight_without_counting_a_win(self):
        saved = [scene('pause')]*5+[scene('renew')]*5
        for room in ((4,12), (5,12)):
            with self.subTest(room):
                receipt = hotel.HotelRound()
                before = [scene('door',(4,12),'I')]*5+[scene('lost',(4,12),'I')]*5
                after = [scene('start',room,'I')]*6+[scene('paid')]*3
                _, actions = self.renew(before+saved+after, receipt=receipt)
                self.assertEqual(actions, ['w','esc','hotel_保留进度','hotel_续订客房','f'])
                self.assertEqual(self.rooms(), ['4/12'] if room == (4,12) else ['4/12','5/12'])
                self.assertFalse(receipt.won or receipt.claimed)

    def test_renew_in_next_room_after_waiting_without_a_door_marker(self):
        frames = [scene('nothing',(3,12),'I')]*260+[scene('pause')]*5+[scene('renew')]*5
        _, actions = self.renew(frames+[scene('start',(4,12),'I')]*6+[scene('paid')]*3)
        self.assertEqual(actions, ['esc','hotel_保留进度','hotel_续订客房','f'])
        self.assertEqual(self.rooms(), ['3/12','4/12'])

    def test_renew_in_supply_room_after_losing_the_room_number(self):
        saved = [scene('pause')]*5+[scene('renew')]*5
        for door, room in (('shop_door', 'door'), ('lost', 'supplies')):
            with self.subTest(door):
                before = [scene('door',(3,12),'IV')]*3+[scene(door,(3,12),'IV')]*2+[scene('dim')]*630
                after = [scene(room,(4,12),'IV')]*25+[scene('start',(5,12),'IV')]*6+[scene('paid')]*3
                _, actions = self.renew(before+saved+after, config={'旅馆难度': '难度 IV'})
                self.assertEqual(actions, ['w','hotel_保留进度','hotel_续订客房',
                                           ('to','恢复生命值'), ('to','补给商店'), 'w','f'])
                self.assertEqual(self.rooms(), ['3/12','4/12','5/12'])

    def test_renew_stops_on_wrong_room_or_total_even_without_a_prompt(self):
        # 暂停页弹出前就确认进了下一间，续订后也不能再往前多算一间。
        passed = [scene('door',(3,12),'I')]*2
        for before, bad in (([], (1,12)), ([], (4,12)), ([], (3,8)), (passed, (4,12))):
            with self.subTest(before=before, bad=bad):
                pages = before+[scene('pause')]*5+[scene('renew')]*5+[scene('nothing',bad,'I')]*5
                msg, actions = self.reenter(pages)
                self.assertEqual(actions, ['w','esc','hotel_保留进度','hotel_续订客房'])
                self.assertEqual(msg, f'续订后应在 2/12 或 3/12，实际房号为 {bad[0]}/{bad[1]}，已停止输入。')

    def test_renew_timeout_reports_the_room_on_the_last_frame(self):
        pages = [scene('pause')]*5+[scene('renew')]*5+[scene('nothing',(3,12),'I')]*600
        msg, actions = self.reenter(pages)
        self.assertEqual(msg, '保留进度重进超时，已停止输入。')
        self.assertEqual(actions, ['w','esc','hotel_保留进度','hotel_续订客房'])
        evidence = [c.args[1] for c in self.info.call_args_list if c.args[0] == '旅馆停止前证据']
        self.assertIn('本帧=(3, 12)，本帧难度=I', evidence[-1])

    def test_reenter_retries_only_the_page_still_showing(self):
        for pause, renew, button in ((18, 5, 'hotel_保留进度'), (5, 18, 'hotel_续订客房')):
            with self.subTest(button):
                msg, actions = self.reenter([scene('pause')]*pause+[scene('renew')]*renew)
                expected = ['w','esc','hotel_保留进度','hotel_续订客房','w']
                expected.insert(expected.index(button), button)
                self.assertEqual(actions, expected)
                i = actions.index(button)
                self.assertGreaterEqual(self.sent_at[i+1]-self.sent_at[i], 2.)
                self.assertEqual(msg, NO_DOOR)

    def test_reenter_retries_three_times_without_extending_timeout(self):
        for page, button in (('pause', 'hotel_保留进度'), ('renew', 'hotel_续订客房')):
            with self.subTest(page):
                pages = [] if page == 'pause' else [scene('pause')]*5
                msg, actions = self.reenter(pages+[scene(page)]*600)
                self.assertEqual(actions.count(button), 4)
                label = button.removeprefix('hotel_')
                logs = [args for args, _ in self.info.call_args_list if args[0] == '旅馆重进']
                target = '返回旅馆界面' if page == 'pause' else '回到房间'
                self.assertEqual(logs.count(('旅馆重进', f'已再次点击「{label}」，等待{target}')), 3)
                self.assertIn('保留进度重进超时', msg)
                elapsed = self.taken[-1]-self.sent_at[actions.index(button)]
                self.assertAlmostEqual(elapsed, hotel.LOAD_SECONDS, delta=.2)

    def test_late_receipt_is_waited_for_without_a_second_click(self):
        """点了以后页面变过又回来：多半已经提交，只是回执慢，不再点。中间只有一张没认出来的，不算变过。"""
        pause, renew, gap = scene('pause'), scene('renew'), scene('unknown')
        for name, pages, saves, renews in (('保留进度', [pause]*5+[gap]*2+[pause]*30+[renew]*5, 1, 1), ('续订客房', [pause]*5+[renew]*5+[gap]*2+[renew]*30, 1, 1),
                                           ('只有一张没认出来', [pause]*9+[gap]+[pause]*9+[renew]*5, 2, 1)):
            with self.subTest(name):
                _, actions = self.reenter(pages)
                self.assertEqual((actions.count('hotel_保留进度'), actions.count('hotel_续订客房')), (saves, renews))

    def test_reenter_does_not_retry_on_unknown_pages(self):
        _, actions = self.reenter([scene('pause')]*5+[scene('unknown')]*20
                                  +[scene('renew')]*5+[scene('unknown')]*20)
        self.assertEqual(actions, ['w','esc','hotel_保留进度','hotel_续订客房','w'])

    def test_unreadable_number_alone_is_not_a_passed_door(self):
        """走门时好几秒读不到房号。又读到原来的房号：同一趟接着走，不算走过门，次数再多也不存档重进。"""
        door, dim = scene('door',(2,12),'I'), scene('dim')
        again = [door]*4+[dim]*30
        msg, actions = self.simulate(again*(hotel.MAX_PASSES+2)+[door]*4+[scene('unknown')]*3+[scene('start',(3,12),'I')]*5
                                     +[scene('door',(3,12),'I')]*4+[scene('unknown')]+[scene('paid')]*3, count=1)
        self.assertEqual(actions, ['w']*(hotel.MAX_PASSES+3)+['f','w'])
        self.assertEqual(self.rooms(), ['2/12','3/12'])
        self.assertEqual(len({id(walker) for walker in self.walkers[:-1]}), 1)
        self.assertIsNot(self.walkers[-1], self.walkers[0])     # 到了下一间，重新找门

    def test_next_number_or_a_fight_proves_the_door_was_passed(self):
        """没见房号变成下一间就读不到了，但接着读到下一间的房号，或开打了：那就是走过去了。"""
        door, dim, last = scene('door',(2,12),'I'), scene('dim'), [scene('paid')]*3
        for name, after, expected in (('下一间的房号', [scene('start',(3,12),'I')]*5, 'f'), ('进门就开打', [scene('battle')]*5, 'combat')):
            with self.subTest(name):
                _, actions = self.simulate([door]*4+[dim]*30+after+last, count=1)
                self.assertEqual((actions, self.rooms()), (['w',expected], ['2/12','3/12']))

    def test_one_misread_next_number_after_an_unreadable_one_is_not_enough(self):
        door, dim, start = scene('door',(2,12),'I'), scene('dim'), scene('start',(3,12),'I')
        _, actions = self.simulate([door]*4+[dim]*5+[start]+[door]*8+[scene('unknown')]*3+[start]*5+[scene('paid')]*3, count=1)
        self.assertEqual((actions, self.rooms()), (['w','w','f'], ['2/12','3/12']))

    def test_number_that_never_comes_back_does_not_send_esc(self):
        with (patch.object(hotel.hotel_special, 'pause_save_action', return_value=None)):
            msg, actions = self.simulate([scene('door',(2,12),'I')]*4+[scene('dim')]*900, count=1)
        self.assertEqual(actions, ['w'])
        self.info.assert_any_call('旅馆重进', '走门后没有进入下一间，准备保留进度并续订重进（第 1/1 次）')

    def test_failed_walk_reenters_once_then_stops_with_its_reason(self):
        door, lost = scene('door',(2,12),'I'), scene('lost',(2,12),'I')
        frames = ([door]*5+[lost]*5+[scene('pause')]*5+[scene('renew')]*5
                  +[door]+[scene('c')]*5+[scene('cc')]*5     # 重进后又弹出选牌页，照样要选
                  +[door]*5+[lost]*9)
        with (patch.object(hotel.hotel_special, 'pause_save_action', side_effect=lambda f,*a:
                           ('保留进度',(210,898)) if f[0]=='pause' else None),
              patch.object(hotel.hotel_entry, 'renew_action', side_effect=lambda f,*a,**kw:
                           ('续订客房',(1742,988)) if f[0]=='renew' else None)):
            msg, actions = self.simulate(frames, count=1)
        self.assertEqual(actions, ['w','esc','hotel_保留进度','hotel_续订客房','2','f','w'])
        self.assertEqual(msg, NO_DOOR)
        self.info.assert_any_call('旅馆停止', NO_DOOR)

    def test_coming_back_to_an_event_room_goes_on_with_the_event(self):
        """随机事件还没开始时没有选门、开战的提示：重进后读到原来的房号和事件的任务，就是回来了。"""
        special, room = hotel.hotel_special, ((7,8),'I')
        with (patch.object(special, 'pause_save_action', side_effect=lambda f,*a:
                           ('保留进度',(210,898)) if f[0]=='pause' else None),
              patch.object(hotel.hotel_entry, 'renew_action', side_effect=lambda f,*a,**kw:
                           ('续订客房',(1742,988)) if f[0]=='renew' else None),
              patch.object(special, 'event_waiting', side_effect=lambda f,*a: f[0]=='phone'),
              patch.object(special, 'event_target', side_effect=lambda f,*a:
                           ('电话开启随机事件','f') if f[0]=='phone' else None)):
            msg, actions = self.simulate([scene('nothing',*room)]*260+[scene('pause')]*5+[scene('renew')]*5
                                         +[scene('phone',*room)]*9+[scene('paid')]*3,
                                         count=1)
        self.assertEqual(actions, ['esc','hotel_保留进度','hotel_续订客房','f'])

    # ---- 走不进下一扇门时，等玩家自己走进去 ----
    ASK, GO_ON = '请手动走进下一扇门，进门后松手就接着打（最多等 3 分钟）', '自动接着打了，键盘鼠标先别动'

    def by_hand(self, *after, failed='寻路', **kw):
        """在 2/12 走不进下一扇门、存好进度重进过一次还是不行，然后 after。返回停止说明和开始等以后发出的操作。"""
        door, lost = scene('door',(2,12),'I'), scene('lost',(2,12),'I')
        renew = [scene('pause')]*5+[scene('renew')]*5
        if failed == '寻路':                              # 走门的人说走不过去
            once = [door]*3+[lost]*5
        elif failed == '次数':                            # 走过几次，读到的还是原来的房号
            once = ([door]*4+[scene('unknown')])*hotel.MAX_PASSES+[door]*3
        elif failed == '房号':                            # 看着像走过了门，一直读不到房号
            once = [door]*3+[scene('unknown')]*640
        else:                                            # 读得到房号，别的都认不出
            once = [scene('nothing',(2,12),'I')]*260
        with (patch.object(hotel.hotel_special, 'pause_save_action', side_effect=lambda f,*a:
                           ('保留进度',(210,898)) if f[0]=='pause' else None),
              patch.object(hotel.hotel_entry, 'renew_action', side_effect=lambda f,*a,**kw:
                           ('续订客房',(1742,988)) if f[0]=='renew' else None)):
            back = [door] if failed != '次数' else []
            msg, actions = self.simulate(once+renew+back+once+list(after), count=1, **kw)
        again = actions.index('hotel_续订客房')+1
        walks = {'寻路': 1, '次数': hotel.MAX_PASSES, '房号': 1}.get(failed, 0)
        self.assertEqual(actions[again:again+walks], ['w']*walks)
        return msg, actions[again+walks:]

    def told(self, key='旅馆寻路'):
        return [c.args[1] for c in self.info.call_args_list if c.args[0] == key]

    def test_player_walks_through_by_hand_and_the_run_goes_on(self):
        lost, door = scene('lost',(2,12),'I'), scene('door',(2,12),'I')
        for name, seen, expected, room in (
                ('读到新房号', [lost]*9+[scene('unknown')]*3+[scene('start',(3,12),'I')]*5+[scene('battle')]*3, ['f','combat'], '3/12'),
                ('原来的选门提示一直在', [door]*20+[scene('door',(3,12),'I')]*5, ['w'], '3/12'),
                ('一进门就开打', [door]*5+[scene('battle')]*3+[scene('door',(3,12),'I')]*5, ['combat','w'], '3/12'),
                ('开打时读到过一次房号', [door]*5+[scene('unknown',(3,12),'I')]+[scene('battle')]*3+[scene('door',(3,12),'I')]*5,
                 ['combat','w'], '3/12'),
                ('在原来的房间弹出选牌页', [scene('c')]*5+[scene('cc')]*5+[door]*20+[scene('start',(3,12),'I')]*5, ['2','f','w','f'], '3/12'),
                ('打开了商店', [scene('shop')]*5+[door]*20+[scene('start',(3,12),'I')]*5, ['esc','w','f'], '3/12')):
            with self.subTest(name):
                msg, actions = self.by_hand(*seen, *[scene('paid')]*3)
                self.assertEqual(actions, expected)
                self.assertIn('非免费', msg)                  # 接上以后照常往下走，直到替身给的停止页
                self.assertEqual(self.told('旅馆房间')[-1], room)
                self.assertEqual([t for t in self.told() if t in (self.ASK, self.GO_ON)], [self.ASK, self.GO_ON])
                self.assertEqual(self.told('旅馆走不进门'), ['换了几个地方环视，都没看到门标'])
                waiting = [state for _, state in self.shown]
                self.assertEqual((set(waiting[:-1]), waiting[-1]), ({True}, False))
                self.assertLess(self.shown[0][0]-self.walked[-1], 1)
                self.assertTrue(all(b[0]-a[0] < 4. for a, b in zip(self.shown, self.shown[1:])))

    def test_walking_by_hand_into_a_fight_with_the_frames_of_a_real_run(self):
        """12-25 实机：跨过门口时读到一次 3/12，接着没有房号就开打，方向键又按了五秒才松；打完、选完两张牌才读到两次 3/12。"""
        fight, cards = [scene('battle')]*90, [scene(kind) for kind in ('c','cc','l','lc') for _ in range(5)]
        def holding(now):
            since = now-self.walked[-1] if self.told()[-1:] == [self.ASK] else 0
            return 0 < since < 11
        noted = []
        with patch.object(self, 'holding', holding):
            msg, actions = self.by_hand(*[scene('door',(2,12),'I')]*45, scene('unknown',(3,12),'I'), *[scene('unknown')]*2, *fight,
                                        *cards, *[scene('door',(3,12),'I')]*5, *[scene('paid')]*3,
                                        on_battle=lambda *a, **kw: noted.append(self.told()[-1]))
        self.assertEqual(actions[0], 'combat')
        self.assertEqual(actions[-1], 'w')                     # 选完牌自己走向下一扇门
        self.assertEqual(noted, [self.GO_ON]*actions.count('combat'))
        self.assertEqual([t for t in self.told() if t in (self.ASK, self.GO_ON)], [self.ASK, self.GO_ON])
        self.assertEqual(self.told('旅馆房间'), ['2/12', '3/12'])

    def test_room_counter_after_walking_by_hand(self):
        door, room = scene('door',(2,12),'I'), scene('start',(3,12),'I')
        for failed in ('次数', '下一步'):
            with self.subTest(failed):
                msg, actions = self.by_hand(*[door]*5, *[room]*5, *[scene('paid')]*3, failed=failed)
                self.assertEqual((actions, self.told('旅馆房间')[-1]), (['f'], '3/12'))
        # 之前看着像走过了门也不算数：这一仗打在原来的房间里，读到新房号才算进了下一间。
        msg, actions = self.by_hand(*[scene('battle')]*3, *[door]*20, *[room]*5, *[scene('paid')]*3, failed='房号')
        self.assertEqual((actions, self.told('旅馆房间')), (['combat','f'], ['2/12','3/12']))
        msg, actions = self.by_hand(*[scene('battle')]*3, *[door]*2000, failed='房号')   # 打完还是没走进去：再等一次，不会没完
        self.assertEqual((actions, self.told().count(self.ASK)), (['combat'], 2))
        self.assertIn('未确认旅馆下一步', msg)
        msg, actions = self.by_hand(*[door]*5, *[scene('start',(4,12),'I')]*5)  # 一口气走过了两间
        self.assertEqual((msg, actions), ('房号或总数与已确认进度不符，未继续输入。', []))

    def test_waiting_for_the_player_is_bounded_and_sends_nothing(self):
        texts = {'寻路': NO_DOOR, '次数': '几次走过门口仍在原来的房间，已停下。',
                 '下一步': '未确认旅馆下一步，已停止输入。请检查当前界面。'}
        for failed, text in texts.items():
            for name, seen in (('房号还在', scene('door',(2,12),'I')), ('什么都认不出', scene('unknown'))):
                with self.subTest(failed=failed, seen=name):
                    msg, actions = self.by_hand(*[seen]*2000, failed=failed)
                    self.assertEqual((msg, actions), (text, []))
                    self.assertEqual(self.told().count(self.ASK), 1)
                    if self.walked:
                        self.assertAlmostEqual(self.taken[-1]-self.walked[-1], hotel.HAND_SECONDS, delta=1)

    def test_leaving_the_round_by_hand_ends_the_wait(self):
        for page in ('lobby', 'home'):
            with self.subTest(page):
                msg, actions = self.by_hand(*[scene('unknown')]*20, *[scene(page)]*20)
                self.assertEqual((msg, actions), (NO_DOOR, []))
                self.assertLess(self.taken[-1]-self.walked[-1], 10)

    def test_hands_off_before_the_run_goes_on(self):
        door, room = scene('door',(2,12),'I'), scene('start',(3,12),'I')
        for name, seen, expected in (('进了门', [door]*5+[room]*90, 'f'), ('开打', [door]*5+[scene('battle')]*90, 'combat')):
            with self.subTest(name):
                def holding(now):  # 走了 5 秒，松一下，又按了 1 秒
                    walked = now-self.walked[-1] if self.walked else 0
                    return walked < 5 or 5.6 < walked < 6.6
                with patch.object(self, 'holding', holding):
                    msg, actions = self.by_hand(*seen, *[scene('paid')]*3)
                self.assertEqual(actions[:1], [expected])
                self.assertGreater(self.sent_at[-len(actions)], self.walked[-1]+6.6+hotel.HANDS_OFF)
        with patch.object(self, 'holding', lambda now: True):
            msg, actions = self.by_hand(*[door]*5, *[room]*2000)
        self.assertEqual((msg, actions), (hotel.TAKEN_OVER, []))

    def test_player_may_look_at_another_window_while_waiting(self):
        door, room = scene('door',(2,12),'I'), scene('start',(3,12),'I')
        def gone(start, end):
            return lambda now: '游戏窗口不在前台' if self.walked and start < now-self.walked[-1] < end else None
        with patch.object(self, 'away', gone(5, 35)):
            msg, actions = self.by_hand(*[door]*60, *[room]*5, *[scene('paid')]*3)
        self.assertEqual((actions, self.told('旅馆房间')[-1]), (['f'], '3/12'))
        self.assertFalse([t for t in self.taken if 5.2 < t-self.walked[-1] < 35])   # 不在前台时取不到画面，不去取
        self.assertFalse([t for t, *_ in self.shown if 5.2 < t-self.walked[-1] < 35])   # 也不用大字盖住他正在看的窗口
        with patch.object(self, 'away', gone(5, 1000)):
            msg, actions = self.by_hand(*[door]*2000)
        self.assertEqual((msg, actions), (NO_DOOR, []))

    def test_no_wait_in_a_child_session_where_any_key_stops_the_run(self):
        door = scene('door',(2,12),'I')
        for failed, text in (('寻路', NO_DOOR), ('次数', '几次走过门口仍在原来的房间，已停下。'),
                             ('下一步', '未确认旅馆下一步，已停止输入。请检查当前界面。')):
            with self.subTest(failed), patch.object(self, 'child', True):
                msg, actions = self.by_hand(*[door]*40, failed=failed)
                self.assertEqual((msg, actions), (text, []))
                self.assertNotIn(self.ASK, self.told())
                self.assertFalse(self.shown)

    def test_pausing_works_while_waiting(self):
        def paused(now):
            if self.told()[-1:] == [self.ASK] and now-self.walked[-1] > 20:
                raise RuntimeError('活动已暂停，停止按键')
        for name, away in (('在游戏里', lambda now: None),
                           ('切到了别的窗口', lambda now: '游戏窗口不在前台' if self.told()[-1:] == [self.ASK] else None)):
            with self.subTest(name), patch.object(self, 'away', away):
                with self.assertRaisesRegex(RuntimeError, '活动已暂停'):
                    self.by_hand(*[scene('door',(2,12),'I')]*2000, on_check=paused)
                self.assertLess(self.taken[-1]-self.walked[-1], 21)

    def test_varying_room_count_uses_confirmed_progress_not_turn_count(self):
        for total in (8, 12, 15):
            r = HotelProgress()
            self.assertFalse(r.observe((total-2,total)))
            self.assertTrue(r.observe((total-2,total)))
            r.door_walked = True
            self.assertFalse(r.observe((total-1,total)))
            self.assertFalse(r.observe(None))
            self.assertFalse(r.observe((total-1,total)))
            self.assertTrue(r.observe((total-1,total)))
            self.assertEqual(r.room,(total-1,total))

    def test_seeing_the_door_passed_replaces_the_second_read_only_for_the_next_room(self):
        def at(room, passed=True, next_seen=True):
            r = HotelProgress()
            r.observe(room), r.observe(room)
            r.door_walked, r.passed, r.next_seen = True, passed, next_seen
            return r
        self.assertTrue(at((8,12)).observe((9,12)))
        self.assertFalse(at((8,12), passed=False).observe((9,12)))
        r = at((8,12), next_seen=False)                  # 走门时只是读不到房号：下一间的也要读到两次
        self.assertEqual([r.observe((9,12)), r.observe((8,12)), r.observe((9,12)), r.observe((9,12))], [False, False, False, True])
        self.assertTrue(at((8,12), next_seen=False).enter_next())
        for wrong in ((10,12), (9,15)):
            r = at((8,12))
            self.assertFalse(r.observe(wrong) or r.observe(wrong))
            self.assertTrue(r.conflict)
        r = at((8,12))
        self.assertFalse(r.observe((8,12)))              # 还在原来的房间，刚才没走过去
        self.assertFalse(r.enter_next() or r.observe((9,12)))
        r = at((8,12))
        self.assertTrue(r.enter_next())
        self.assertEqual((r.room, r.door_walked, r.passed), ((9,12), False, False))
        self.assertFalse(r.enter_next())                 # 只加一次
        self.assertFalse(r.observe((9,12)) or r.observe((9,12)) or r.conflict)
        self.assertFalse(at((12,12)).enter_next() or at((8,12), passed=False).enter_next())

    def test_lost_focus_ends_the_run_also_while_walking(self):
        for frames in ([scene('unknown')]*3+[scene('door',(1,12),'I')], [scene('door',(1,12),'I')]):
            with self.subTest(frames[0][0]), self.assertRaisesRegex(RuntimeError,'lost focus'):
                self.simulate(frames,lose_on_move=True)

    def test_progress_is_not_an_enemy_counter_and_requires_two_observations(self):
        self.assertEqual(parse_progress(('进度','10/15','辉煌岁月层级难度I')),(10,15))
        self.assertIsNone(parse_progress(('击败所有敌人','0/6')))
        self.assertIsNone(parse_progress(('进度','16/15','辉煌岁月层级难度I')))
        self.assertIsNone(parse_progress(('进度','2/15','3/15','辉煌岁月层级难度I')))
        r = HotelProgress()
        self.assertFalse(r.observe((1,12)))
        self.assertFalse(r.observe(None))
        self.assertFalse(r.observe((1,12)))
        self.assertTrue(r.observe((1,12)))
        r.door_walked = True
        r.begin_provisional()
        r.sent.add('combat')
        self.assertFalse(r.observe((2,12)))
        self.assertTrue(r.observe((2,12)))
        self.assertIn('combat',r.sent)
        self.assertIsNone(HotelProgress().room)  # New task starts a fresh session.

    def test_activity_keys_allows_bounded_s_only(self):
        from src.estate_live import LiveInput
        native = object.__new__(LiveInput)
        with self.assertRaisesRegex(RuntimeError, '不支持的操作'):
            native.activity_keys(('s',), 1.5, lambda: None)
        with self.assertRaisesRegex(RuntimeError, '不支持的操作'):
            native.activity_keys(('s',), 0., lambda: None)
        with (patch.object(native, 'clickable'),
              patch.object(native, '_wait_keys_clear'),
              patch('src.estate_live.win32api.GetAsyncKeyState', return_value=0),
              patch('src.daily_flow.key_runtime.hold_keys') as hold):
            native._key_controller = Mock()
            native.activity_keys(('s',), .90, lambda: None)
            hold.assert_called_once()
            self.assertEqual(hold.call_args.args[1:3], (('s',), .90))

    def test_tier_flicker_does_not_drop_move_confirmation(self):
        # 房号已授权后，难度文字在 'I' 和 None 间闪烁不应导致同一移动动作被判不一致
        frames = [scene('door',(1,8),tier) for tier in ('I','I',None,'I')]
        msg, actions = self.simulate(frames+[scene('paid')]*3, count=1)
        self.assertEqual(actions, ['w'])
        self.assertIn('非免费', msg)

    def _run_register_scenario(self, scene_fn, *, config=None, fail_fallback_hover=False):
        now = [0.]
        clicks = []
        infos = []
        window = SimpleNamespace(hwnd=17)
        task = SimpleNamespace(
            config=config or {},
            executor=SimpleNamespace(feature_set=object(), method=SimpleNamespace(hwnd_window=window)),
            next_frame=lambda: scene_fn(now[0]),
            sleep=lambda n: now.__setitem__(0, now[0] + n),
            check_exit_policy=lambda: None,
            info_set=lambda k, v: infos.append((k, v)),
        )
        entries = {
            'register': ('登记入住难度I', (1518, 988)),
            'other_tier': ('登记入住难度III', (1518, 988)),
            'tier': ('选择难度I', (116, 959)),
            'lobby': ('选择辉煌岁月层级', (1235, 981)),
            'renew': ('续订客房', (1742, 988)),
        }
        roster = hotel.hotel_roster
        team = roster.TeamState(active='cinderella', members=('cinderella', 'tinsley', None, None), source='hotel_slots', confidence=1.0)
        picked = {
            'roster': roster.RosterDecision(True, 'register', ('选人登记入住', (1715, 988)), team=team, reason='完成'),
            'grey': roster.RosterDecision(True, 'ready', None, team=team, reason='等「登记入住」亮起'),
        }
        cards = {
            'c': ('选择催化剂', (960, 512)),
            'cc': ('确认催化剂', (1638, 989)),
        }

        def click_client(label, point, check):
            if fail_fallback_hover and point == hotel.REGISTER_FALLBACK_POINT:
                raise hotel._ChangedBeforeClick
            check()
            clicks.append((round(now[0], 2), label, point))

        native = SimpleNamespace(
            size=(1920, 1080), hwnd_window=window, target=17, point=(0, 0),
            check=lambda: None,
            send_reward_esc=lambda check: None,
            click_client=click_client,
            activity_keys=lambda ks, sec, check, release_when=None: (check(), clicks.append((round(now[0], 2), ks[0], None))),
        )
        with (
            patch.object(hotel, 'FrameGate', return_value=SimpleNamespace(accept=lambda f, *a, **kw: f)),
            patch.object(hotel, 'monotonic', side_effect=lambda: now[0]),
            patch.object(hotel, 'check_key_runtime'),
            patch.object(go_home.HomeRun, 'run'),
            patch.object(hotel.battle_mode, 'ensure_simple'),
            patch.object(hotel.hotel_entry, 'entry_action', side_effect=lambda f, *a: entries.get(f[0])),
            patch.object(hotel.hotel_entry, 'renew_tier', return_value='I'),
            patch.object(roster, 'roster_action', side_effect=lambda f, *a, **kw: picked.get(f[0])),
            patch.object(hotel.hotel_cards, 'cards_action', side_effect=lambda f, *a, **kw: cards.get(f[0])),
            patch.object(hotel.hotel_door, 'room_evidence', side_effect=lambda f, *a: f[1:]),
            patch.object(hotel.hotel_special, 'stop_reason', side_effect=lambda f, *a: '非免费，停止' if f[0] == 'paid' else None),
        ):
            msg = hotel.run_hotel(task, native, SimpleNamespace(assert_valid=lambda: None), SimpleNamespace(assert_clear=lambda: None))
        return msg, clicks, infos

    def test_register_retries_at_most_twice_with_fallback_point_when_stuck(self):
        msg, clicks, infos = self._run_register_scenario(lambda t: scene('register'))
        reg_clicks = [(t, pt) for t, label, pt in clicks if label == 'hotel_登记入住难度I']
        self.assertEqual(len(reg_clicks), 1 + hotel.REGISTER_MAX_RETRIES)
        self.assertEqual([pt for _, pt in reg_clicks], [
            (1518, 988),
            (1518, 988),
            hotel.REGISTER_FALLBACK_POINT,
        ])
        self.assertGreaterEqual(reg_clicks[1][0] - reg_clicks[0][0], hotel.REGISTER_RETRY_WAIT)
        self.assertGreaterEqual(reg_clicks[2][0] - reg_clicks[1][0], hotel.REGISTER_RETRY_WAIT)
        self.assertIn('已点击并重试登记入住', msg)
        retry_logs = [v for k, v in infos if k == '旅馆重试']
        self.assertEqual(retry_logs, [
            '登记入住难度I 1/2（1518,988）',
            '登记入住难度I 2/2（1558,988）',
        ])

    def test_register_fallback_hover_change_falls_back_to_primary_point(self):
        msg, clicks, _ = self._run_register_scenario(lambda t: scene('register'), fail_fallback_hover=True)
        reg_clicks = [pt for _, label, pt in clicks if label == 'hotel_登记入住难度I']
        self.assertEqual(reg_clicks, [(1518, 988), (1518, 988), (1518, 988)])
        self.assertIn('已点击并重试登记入住', msg)

    def test_register_never_retries_on_loading_buff_room_or_mismatched_page(self):
        cases = {
            'loading': lambda t: scene('register') if t < 1 else scene('unknown'),
            'short_wait_then_room': lambda t: scene('register') if t < 4 else scene('paid', (1, 12), 'I'),
            'buff_after_wait': lambda t: scene('register') if t < 1 else (scene('c') if t < 10 else scene('paid', (1, 12), 'I')),
            'wrong_tier': lambda t: scene('register') if t < 1 else scene('other_tier'),
            'lobby': lambda t: scene('register') if t < 1 else scene('lobby'),
            'switch_tier': lambda t: scene('register') if t < 1 else scene('tier'),
        }
        for name, fn in cases.items():
            with self.subTest(case=name):
                _, clicks, _ = self._run_register_scenario(fn)
                reg_clicks = [label for _, label, _ in clicks if label == 'hotel_登记入住难度I']
                self.assertEqual(reg_clicks, ['hotel_登记入住难度I'])

    def test_register_retries_once_then_enters_room_without_extra_click(self):
        def fn(t):
            if t < 7.0:
                return scene('register')
            return scene('paid', (1, 12), 'I')

        msg, clicks, _ = self._run_register_scenario(fn)
        reg_clicks = [(t, pt) for t, label, pt in clicks if label == 'hotel_登记入住难度I']
        self.assertEqual(len(reg_clicks), 2)
        self.assertIn('非免费', msg)

    def test_pick_page_and_renew_are_clicked_again_only_while_nothing_changed(self):
        """选人页的「登记入住」和「续订客房」偶尔点了没反应：那一页原样停着、按钮还亮，才再点，最多两次。"""
        room = scene('paid', (1, 12), 'I')
        for page, label in (('roster', '选人登记入住'), ('renew', '续订客房')):
            for name, pages, count, said in (
                    ('一直没反应', lambda t: scene(page), 1 + hotel.REGISTER_MAX_RETRIES, '已点击并重试登记入住'),
                    ('第二次点上了', lambda t: scene(page) if t < 7 else room, 2, '非免费'),
                    ('读图很慢', lambda t: scene(page) if t < 1 else scene('unknown') if t < 40 else room, 1, '非免费'),
                    ('按钮灰了', lambda t: scene(page) if t < 1 else scene('grey'), 1, '未重复提交'),
                    ('退回大厅', lambda t: scene(page) if t < 1 else scene('lobby'), 1, '未重复提交')):
                with self.subTest(label, case=name):
                    message, clicks, _ = self._run_register_scenario(pages)
                    self.assertEqual([what for _, what, _ in clicks], ['hotel_'+label]*count)
                    self.assertEqual(len({point for *_, point in clicks}), 1)
                    self.assertTrue(all(b[0]-a[0] >= hotel.REGISTER_RETRY_WAIT for a, b in zip(clicks, clicks[1:])))
                    self.assertIn(said, message)

    def test_register_retry_requires_roster_not_submitted(self):
        now = [0.]
        clicks = []
        window = SimpleNamespace(hwnd=17)
        team = hotel.hotel_roster.TeamState(active='cinderella', members=('cinderella', 'tinsley', None, None), source='hotel_slots', confidence=1.0)
        task = SimpleNamespace(
            config={},
            executor=SimpleNamespace(feature_set=object(), method=SimpleNamespace(hwnd_window=window)),
            next_frame=lambda: scene('roster_done') if now[0] < 1.0 else scene('register'),
            sleep=lambda n: now.__setitem__(0, now[0] + n),
            check_exit_policy=lambda: None,
            info_set=Mock(),
        )
        native = SimpleNamespace(
            size=(1920, 1080), hwnd_window=window, target=17, point=(0, 0),
            check=lambda: None,
            send_reward_esc=lambda check: None,
            click_client=lambda label, pt, check: (check(), clicks.append(label)),
            activity_keys=lambda ks, sec, check, release_when=None: None,
        )
        with (
            patch.object(hotel, 'FrameGate', return_value=SimpleNamespace(accept=lambda f, *a, **kw: f)),
            patch.object(hotel, 'monotonic', side_effect=lambda: now[0]),
            patch.object(hotel, 'check_key_runtime'),
            patch.object(hotel.hotel_roster, 'roster_action', side_effect=lambda f, *a, **kw:
                         hotel.hotel_roster.RosterDecision(True, 'register', ('选人登记入住', (1715, 988)), team=team, reason='完成')
                         if f[0] == 'roster_done' else None),
            patch.object(hotel.hotel_entry, 'entry_action', side_effect=lambda f, *a:
                         ('登记入住难度I', (1518, 988)) if f[0] == 'register' else None),
            patch.object(hotel.hotel_door, 'room_evidence', side_effect=lambda f, *a: f[1:]),
            patch.object(hotel.hotel_special, 'stop_reason', return_value=None),
        ):
            msg = hotel.run_hotel(task, native, SimpleNamespace(assert_valid=lambda: None), SimpleNamespace(assert_clear=lambda: None))
        self.assertEqual(clicks, ['hotel_选人登记入住'])
        self.assertIn('未重复提交', msg)

    def test_catalyst_reforge_fires_after_provisional_combat_entry(self):
        # 进门没读到新房号就直接开打（run.door_walked 与 run.provisional 仍为 True），
        # 战后弹出「催化剂重塑」，必须正常按 F 确认而不是被 door_walked/provisional 拦住直到超时。
        special = hotel.hotel_special
        with patch.object(special, 'catalyst_reforge_action', side_effect=lambda f,*a:
                          special.CATALYST_REFORGE if f[0]=='reforge' else None):
            msg, actions = self.simulate([scene('door',(2,12),'I'), scene('battle'), scene('reforge'), scene('paid')])
        self.assertEqual(actions, ['w','combat','f'])
        self.assertIn('非免费', msg)

    def _run_refresh_case(self, state_fn, *, stop_at=4.0, drift_on_click=None, team_scoring=False,
                          settlement_at=None, freeze_on_click=False):
        now = [0.]
        clicks = []
        calls = [0]
        window = SimpleNamespace(hwnd=19)
        blank_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        checking = [False]
        drifted = [False]

        def settlement_visible():
            return (settlement_at == 'before_click' and checking[0]
                    or settlement_at == 'after_click' and 'hotel_刷新催化剂' in clicks)

        def next_frame():
            nonlocal freeze_on_click
            calls[0] += 1
            if freeze_on_click and checking[0]:
                freeze_on_click = False
                reconnect.recovered()  # 点下去之前截图停了一下，拿到的是恢复后的第一张
            if settlement_visible():
                frame = blank_frame.copy()
                frame[731:796, 970:1300] = 230  # 同一 #658 弹窗按钮几何，走真实识别。
                return frame
            return blank_frame

        def click_client(label, pt, check):
            checking[0] = True
            try:
                check()
                clicks.append(label)
            finally:
                checking[0] = False
                if drift_on_click is not None and label == 'hotel_刷新催化剂':
                    drifted[0] = True

        task = SimpleNamespace(
            config={'旅馆智能选卡': True, '自动刷新三选一': True, '旅馆选牌策略': '伤害',
                    '伤害类型偏向': '普攻', '旅馆难度': '难度 I'},
            executor=SimpleNamespace(feature_set=object(), method=SimpleNamespace(hwnd_window=window)),
            next_frame=next_frame,
            ocr=lambda **kw: (),
            sleep=lambda n: now.__setitem__(0, now[0] + n),
            check_exit_policy=lambda: None,
            info_set=Mock(),
        )
        def cur():
            st = state_fn(now[0], len(clicks), calls[0])
            if drift_on_click is not None:
                if checking[0] and not drifted[0]:
                    # 最后新帧仍是同一个刷新动作，只改变次数/余额，多次读取同帧不改变动作。
                    st = (*drift_on_click, 'refresh')
                elif drifted[0]:
                    # 退出 before_click 后给一张可直接选择的牌，验证撤回待核后正常继续。
                    st = (*drift_on_click, 'pick' if not clicks else 'stop')
            return (*st, '催化剂') if len(st) == 4 else st

        titles_seen = []

        def words(_f, _t, *box):
            if box == hotel.hotel_special.ROOM_TITLE:
                title = cur()[4] + '选择' if cur()[3] != 'blank' else ''
                titles_seen.append(title)
                return (title,)
            if box == hotel.hotel_refresh.REFRESH_INFO_BOX:
                info = cur()[1]
                return () if info is None else (f'{info[0]}|剩余次数：{info[1]}/{info[2]}',)
            return ()

        native = SimpleNamespace(
            size=(1920, 1080), hwnd_window=window, target=19, point=(0, 0),
            check=lambda: None,
            send_reward_esc=lambda check: None,
            click_client=click_client,
            activity_keys=lambda ks, sec, check, release_when=None: clicks.append(f'key:{ks[0]}'),
        )
        def fake_cards_action(frame, t, **kw):
            names, info, coins, tag, kind = cur()
            if team_scoring and tag == 'refresh':
                decision = hotel.hotel_strategy.should_refresh(
                    kind, names, t._hotel_team, free_left=info[1],
                    cost=info[0], tickets=coins, preferred_track='通用')
                if decision.should_refresh and not getattr(t, '_hotel_refresh_page_blocked', False):
                    return '刷新' + kind, hotel.hotel_refresh.REFRESH_POINT
                choice = hotel.hotel_strategy.choose_card_index(kind, names, t._hotel_team)
                return '选择' + kind, hotel.hotel_cards.CARD_CENTERS[choice.index]
            if tag == 'refresh' and not getattr(t, '_hotel_refresh_page_blocked', False):
                return '刷新' + kind, hotel.hotel_refresh.REFRESH_POINT
            if tag == 'pick':
                return '选择' + kind, hotel.hotel_cards.CARD_CENTERS[0]
            if tag == 'next':
                # 这一帧已经是另一组有可点击、付费刷新按钮的牌，不依赖上页锁。
                return '刷新' + kind, hotel.hotel_refresh.REFRESH_POINT
            if getattr(t, '_hotel_refresh_page_blocked', False):
                return '选择' + kind, hotel.hotel_cards.CARD_CENTERS[0]
            return None

        folder = self.enterContext(TemporaryDirectory())
        journal = ActionJournal(Path(folder) / 'pending.json', Path(folder) / 'estate.txt')
        refresh_journal = journal.for_module('hotel_refresh')
        run = stop_outcome.Run.begin(journal)
        recognized = hotel.hotel_team.TeamState('cinderella', ('cinderella', None, None, None),
                                               'hotel_bar', .9, complete=False)
        verify_team = nullcontext() if team_scoring else patch.object(
            hotel.hotel_team.Team, 'read_bar', autospec=True,
            side_effect=lambda team, frame: team.update(recognized))
        modal_reader = nullcontext() if settlement_at is None else patch.object(
            hotel.hotel_special, '_read',
            side_effect=lambda f, t, *box: ('客房寻珍',) if settlement_visible()
            and box == hotel.hotel_special.MODAL_TITLE else ())
        with (
            verify_team, modal_reader,
            patch.object(hotel, 'FrameGate', return_value=SimpleNamespace(accept=lambda f, *a, **kw: f)),
            patch.object(hotel, 'monotonic', side_effect=lambda: now[0]),
            patch.object(hotel, 'check_key_runtime'),
            patch.object(hotel, '_read', side_effect=words),
            patch.object(hotel.hotel_fight, 'RoomPlayer', return_value=SimpleNamespace(clock=False, step=lambda *a: {'page': 'unknown'})),
            patch.object(hotel.fight_icon, 'visible', return_value=False),
            patch.object(hotel.hotel_door, 'room_evidence', side_effect=lambda f, *a: ((2, 12), 'I')),
            patch.object(hotel.hotel_door, 'room_prompt', return_value=None),
            patch.object(hotel.hotel_special, 'stop_reason', side_effect=lambda f, *a: '停止' if now[0] >= stop_at else None),
            patch.object(hotel.hotel_cards, 'card_names', side_effect=lambda f, t, k: cur()[0] if k == cur()[4] else ()),
            patch.object(hotel.hotel_refresh, 'refresh_button', side_effect=lambda f, t, k: (hotel.hotel_refresh.REFRESH_POINT, cur()[1][1], cur()[1][0])),
            patch.object(hotel.hotel_refresh, 'ticket_balance', side_effect=lambda f, t: cur()[2]),
            patch.object(hotel.hotel_cards, 'cards_action', side_effect=fake_cards_action),
        ):
            if settlement_at is None:
                message = hotel.run_hotel(task, native, SimpleNamespace(assert_valid=lambda: None), journal)
            else:
                message = hotel.hotel_special.MODALS['客房寻珍']
                with self.assertRaisesRegex(RuntimeError, message):
                    hotel.run_hotel(task, native, SimpleNamespace(assert_valid=lambda: None), journal)
                self.assertEqual(INTERRUPTIONS.hard_stop, message)
        pending = json.loads(refresh_journal.path.read_text(encoding='utf-8')) if refresh_journal.path.exists() else None
        info = {call.args[0]: call.args[1] for call in task.info_set.call_args_list}
        report = stop_outcome.hotel_result('旅馆', message, info, run)
        # 只锁旅馆局内刷新，不扩展到历练精力或其他日常操作。
        journal.for_module('training').assert_clear()
        journal.for_module('mail').assert_clear()
        self.assertNotIn('hotel_refresh', journal.orchestration_locks())
        return task, clicks, pending, report, titles_seen

    def test_initial_catalyst_refresh_recognizes_team_before_spending(self):
        names = ('变色钴', '萃取钴', '暗淡蓝')
        team_state = hotel.hotel_team.TeamState(
            'tinsley', ('tinsley', None, None, None), 'hotel_bar', .9, complete=False)
        opts = dict(free_left=3, cost=20, tickets=200, preferred_track='通用')
        self.assertTrue(hotel.hotel_strategy.should_refresh(
            '催化剂', names, hotel.hotel_team.DEFAULT, **opts).should_refresh)
        self.assertFalse(hotel.hotel_strategy.should_refresh(
            '催化剂', names, team_state, **opts).should_refresh)

        def state(t, n_clicks, _c):
            return names, (20, 3, 3), 200, 'refresh' if not n_clicks else 'stop'

        with (
            patch.object(hotel.hotel_team.Team, 'entered_room'),
            patch.object(hotel.hotel_team.Team, 'read_bar', autospec=True,
                         side_effect=lambda team, frame: team.update(team_state)) as read_team,
        ):
            _, clicks, pending, _, _ = self._run_refresh_case(state, team_scoring=True)
        self.assertTrue(read_team.called)
        self.assertEqual(clicks, ['key:3'])
        self.assertIsNone(pending)

    def test_unverified_lead_blocks_paid_but_not_free_catalyst_refresh(self):
        names = ('变色钴', '萃取钴', '暗淡蓝')
        new_names = ('发烟硫', '绿铜矿', '红石髓')
        for cost in (20, 0):
            with self.subTest(cost=cost):
                def state(t, n_clicks, _c):
                    if not n_clicks:
                        return names, (cost, 3, 3), 200, 'refresh'
                    return new_names, (cost, 2, 3), 200, 'stop'

                with (patch.object(hotel.hotel_team.Team, 'entered_room'),
                      patch.object(hotel.hotel_team.Team, 'read_bar')):
                    _, clicks, pending, _, _ = self._run_refresh_case(state, team_scoring=True)
                if cost:
                    self.assertNotIn('hotel_刷新催化剂', clicks)
                    self.assertTrue(any(click.startswith('key:') for click in clicks))
                else:
                    self.assertEqual(clicks, ['hotel_刷新催化剂'])
                self.assertIsNone(pending)

    def test_settlement_hard_stops_paid_refresh_and_preserves_receipt(self):
        self.addCleanup(INTERRUPTIONS.clear)
        names = ('斜长晶', '寒水方', '振钴华')
        for when in ('before_click', 'after_click'):
            with self.subTest(when=when):
                INTERRUPTIONS.clear()
                def state(*_):
                    return names, (20, 3, 3), 200, 'refresh'
                _, clicks, pending, report, _ = self._run_refresh_case(state, settlement_at=when)
                self.assertEqual(clicks, [] if when == 'before_click' else ['hotel_刷新催化剂'])
                self.assertEqual(pending['module_id'], 'hotel_refresh')
                self.assertIn('200 → 180', pending['expected_effect'])
                self.assertIn('3 → 2', pending['expected_effect'])
                self.assertTrue(report.pending)

    def test_refresh_before_click_rejects_count_or_balance_drift(self):
        old_names = ('斜长晶', '寒水方', '振钴华')
        for label, changed_info, changed_coins in (
                ('剩余次数变化', (20, 2, 3), 200),
                ('余额变化', (20, 3, 3), 180)):
            with self.subTest(label):
                def state(t, n_clicks, n_calls):
                    return old_names, (20, 3, 3), 200, 'refresh'
                task, clicks, pending, report, _ = self._run_refresh_case(
                    state, stop_at=2., drift_on_click=(old_names, changed_info, changed_coins))
                self.assertEqual(clicks, ['key:1'])  # 没有付费点击，撤回后仍按目标难度 I 继续选卡。
                self.assertIsNone(pending)
                self.assertNotIn('与目标难度', report.reason)

    def test_freeze_right_before_paid_refresh_waits_for_another_look(self):
        """付费换牌点下去之前画面停了一下：这次不点，重新认过再点，也只付一次。"""
        old_names, new_names = ('斜长晶', '寒水方', '振钴华'), ('发烟硫', '绿铜矿', '红石髓')

        def state(t, n_clicks, _c):
            return ((old_names, (20, 3, 3), 200, 'refresh') if n_clicks == 0 else
                    (new_names, (20, 2, 3), 180, 'pick' if n_clicks == 1 else 'stop'))
        for freeze in (False, True):
            with self.subTest(freeze=freeze):
                task, clicks, pending, _, _ = self._run_refresh_case(state, stop_at=5., freeze_on_click=freeze)
                self.assertEqual(clicks, ['hotel_刷新催化剂', 'key:1'])
                self.assertIsNone(pending)
                self.assertEqual(task.info_set.call_args_list.count(
                    call('旅馆复核', '页面或目标发生变化，未点击，重新识别')), int(freeze))

    def test_paid_refresh_anomalies_stop_the_round_with_durable_receipt(self):
        old_names = ('斜长晶', '寒水方', '振钴华')
        new_names = ('发烟硫', '绿铜矿', '红石髓')
        for label, after, tickets in (
                ('一次减少2次', (20, 1, 3), 180),
                ('多扣招待券', (20, 2, 3), 160),
                ('扣费未核实', (20, 2, 3), 200),
                ('次数未核实', (20, 3, 3), 180),
                ('读不到刷新结果', None, None)):
            with self.subTest(label):
                def state(t, n_clicks, _c):
                    if n_clicks == 0:
                        return old_names, (20, 3, 3), 200, 'refresh'
                    return new_names, after, tickets, 'refresh'
                task, clicks, pending, report, _ = self._run_refresh_case(state, stop_at=8.)
                self.assertEqual(clicks, ['hotel_刷新催化剂'])
                self.assertTrue(task._hotel_refresh_page_blocked)
                self.assertEqual(pending['module_id'], 'hotel_refresh')
                self.assertIn('200 → 180', pending['expected_effect'])
                self.assertIn('3 → 2', pending['expected_effect'])
                self.assertTrue(pending['uncertain'])
                self.assertTrue(report.pending)
                self.assertIn('hotel-refresh', report.record)

    def test_pending_paid_refresh_cannot_follow_a_different_choice_page(self):
        old_names = ('斜长晶', '寒水方', '振钴华')
        other_names = ('弹奏竖琴', '开幕鸣铳', '鸢盾与骑枪')
        def state(t, n_clicks, _c):
            if n_clicks == 0:
                return old_names, (20, 3, 3), 200, 'refresh'
            if t < 1.2:
                return ('', '', ''), (20, 3, 3), 200, 'blank'
            # 下一种牌组有足够余额并亮起刷新。即使“碰巧”读到恰减一次、恰扣20，也不是原页回执。
            return other_names, (20, 2, 3), 180, 'next', '礼宾卡'
        _, clicks, pending, report, seen = self._run_refresh_case(state, stop_at=8.)
        self.assertIn('礼宾卡选择', seen)
        self.assertEqual(clicks, ['hotel_刷新催化剂'])
        self.assertIn('已切换选牌页面', pending['uncertain'])
        self.assertTrue(report.pending)

    def test_exact_paid_refresh_clears_pending_only_after_fresh_proof(self):
        old_names = ('斜长晶', '寒水方', '振钴华')
        new_names = ('发烟硫', '绿铜矿', '红石髓')
        def state(t, n_clicks, _c):
            if n_clicks == 0:
                return old_names, (20, 3, 3), 200, 'refresh'
            if t < 1.2:
                return new_names, (20, 3, 3), 200, 'refresh'
            return new_names, (20, 2, 3), 180, 'pick' if n_clicks == 1 else 'stop'
        task, clicks, pending, report, _ = self._run_refresh_case(state, stop_at=5.)
        self.assertEqual(clicks, ['hotel_刷新催化剂', 'key:1'])  # 正常核验后按目标 I 继续选牌。
        self.assertIsNone(pending)
        self.assertFalse(task._hotel_refresh_page_blocked)
        self.assertNotIn('与目标难度', report.reason)

    def test_free_refresh_anomalies_keep_existing_page_fallback(self):
        old_names = ('斜长晶', '寒水方', '振钴华')
        new_names = ('发烟硫', '绿铜矿', '红石髓')
        for after in ((0, 1, 3), (0, 3, 3)):
            with self.subTest(after):
                def state(t, n_clicks, _c):
                    if n_clicks == 0:
                        return old_names, (0, 3, 3), 200, 'refresh'
                    return new_names, after, 200, 'refresh'
                task, clicks, pending, _, _ = self._run_refresh_case(state, stop_at=4.)
                self.assertEqual(clicks.count('hotel_刷新催化剂'), 1)
                self.assertTrue(task._hotel_refresh_page_blocked)
                self.assertIn('key:1', clicks)
                self.assertIsNone(pending)
