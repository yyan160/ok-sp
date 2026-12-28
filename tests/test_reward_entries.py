"""四个领奖入口共用合成画面序列，核对点击、待核验记录和停止位置。"""
import json
import unittest

from src.daily_flow.actions import WindowLeaseManager
from src.daily_flow.contracts import ModuleStatus
from src.daily_flow.modules.detective import DetectiveModule
from src.daily_flow.modules.mail import MailModule
from src.daily_flow.modules.pc_ui import page
from src.daily_flow.modules.reward_ui import CLOSE, ESC, MAIL, PC, UNKNOWN, Profile, Target
from src.daily_flow.modules.roam import RoamModule
from src.daily_flow.modules.signin import SignInModule
from tests import test_detective as detective
from tests import test_roam_receipt as roam
from tests import test_signin_entry_recheck as signin


@unittest.skipIf(detective.np is None, '合成画面需要 NumPy')
class RewardEntryTests(detective.StageHarness):
    def replay(self, module, phases, expected, status, verified, unknown):
        self.info.clear()
        self.screens = detective.Screens(self.clock, phases)
        driver = detective.Driver(self.screens, self.task)
        send = driver.send
        actions = []

        def record(key, boxes):
            pending = None
            if self.journal.has_pending():
                pending = json.loads(self.journal.path.read_text(encoding='utf-8'))['target_key']
            target, = (t for t in boxes if t.key == key)
            actions.append((key, target.point, pending))
            send(key, boxes)

        driver.send = record
        with WindowLeaseManager().acquire() as lease:
            result = module(Profile(execution_scope=PC)).execute(
                self.task, lease, self.gateway, driver, self.screens)
        self.assertEqual(actions, expected)
        self.assertEqual(result.actions, len(expected))
        self.assertEqual(self.info.count(('当前页面', UNKNOWN)), unknown)
        self.assertEqual((result.status, result.verified_actions), (status, verified), result.note)
        self.assertEqual(result.returned_home, status == ModuleStatus.COMPLETED)
        self.assertEqual(self.journal.has_pending(), status == ModuleStatus.UNCERTAIN)
        return result

    def check_entry(self, module, menu, entry, ready, claim, done, tail=(), extra=()):
        unknown = detective.U
        home = detective.HOME_VIEW
        self.replay(module, [[unknown]], [], ModuleStatus.FAILED, 0, 36 + 8)

        start = [[menu], [ready], [detective.OVERLAY_VIEW]]
        key, point = claim
        clicks = [(*entry, None), (key, point, key), (CLOSE, (960, 910), key)]
        # 关弹层后短暂读不到页面，随后两帧确认同一笔奖励。
        self.replay(module, [*start, [unknown, unknown, done], *tail, [home]],
                    [*clicks, *extra, (ESC, None, None)], ModuleStatus.COMPLETED, 1, 2)

        # 同样的点击后直接回到主界面，不能当作到账，下一轮也不能再点。
        stopped = self.replay(module, [*start, [unknown, unknown, home]], clicks,
                              ModuleStatus.UNCERTAIN, 0, 2)
        self.assertIn('领取结果不明，未重试', stopped.note)
        saved = self.journal.path.read_bytes()
        pending = json.loads(saved)
        self.assertEqual((pending['module_id'], pending['target_key'], pending['expected_page']),
                         (module.module_id, key, ready.page))
        self.assertTrue(pending['overlay_close_attempted'])
        self.replay(module, start, [], ModuleStatus.UNCERTAIN, 0, 0)
        self.assertEqual(self.journal.path.read_bytes(), saved)

    def test_signin(self):
        self.check_entry(SignInModule, signin.MENU_V, ('events_entry', (449, 481)),
                         signin.SG_READY, ('signin_claim', (818, 772)), signin.SG_DONE,
                         [[signin.EV_DONE]], [('calendar_entry', (136, 212), None)])

    def test_mail(self):
        ready = page(MAIL, (Target('mail_all', (380, 980)),), ('all_ready',))
        self.check_entry(MailModule, signin.MAIL_MENU, ('mail_entry', (1414, 326)),
                         ready, ('mail_all', (380, 980)), page(MAIL, payload=('all_done',)))

    def test_roam(self):
        ready = roam.roam(100, targets=(Target('footprint_claim', (328, 342)),))
        self.check_entry(RoamModule, roam.MENU_ROAM, ('roam_entry', (559, 481)),
                         ready, ('footprint_claim', (328, 342)), roam.roam(100, done=roam.TIERS))

    def test_detective(self):
        self.check_entry(DetectiveModule, detective.MENU_VIEW, ('pass_entry', (1466, 460)),
                         detective.TASKS_READY, ('pass_tasks_claim', (1404, 989)), detective.TASKS_DONE,
                         [[detective.TRACK_DONE]], [('pass_track_tab', (797, 64), None)])
