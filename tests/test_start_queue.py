"""常驻任务在轮转时点「开始」：真实的 OK 启动控制器和执行器循环，只替换启动游戏这一步。"""
import hashlib
import inspect
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src import start_queue
from src.daily_flow.actions import acquire_window_lease
from tests import test_child_switch as base

if base.HAS_OK:
    from ok.core.start_controller import StartController
    from ok.task.TaskExecutor import TaskExecutor
    from ok.util import blur as ok_blur
    from src.tasks import FramePumpTask as pump_module

OK_CHANGED = ('OK 的启动流程有变化。核对 src/start_queue.py 的假设仍然成立：任务先进入待启动列表；_do_start(None) 执行完整启动，'
              '最后用 _mark_task_enabled 启用列表里的任务。确认后更新这里的值。')


class StartQueueTests(base.ExecutorLoopTests):
    def setUp(self):
        super().setUp()
        signals = Mock()
        for mocker in (patch('ok.core.start_controller.og', self.og), patch('ok.core.start_controller.communicate', signals),
                       patch.object(StartController, 'check_auto_hdr'),
                       patch.object(StartController, '_start_gpu_driver_post_processing_check')):
            mocker.start()
            self.addCleanup(mocker.stop)
        self.controller = StartController({'windows': {'start_exe': True}}, self.executor.exit_event)
        self.og.app = SimpleNamespace(start_controller=self.controller, tr=str)
        self.starts, self.during, self.launched = [], lambda: None, True
        self.controller.start_device = self.start_device
        self.dm.do_refresh = self.refresh = Mock()
        start_queue.install_full_start(self.controller)
        self.other = self.task(type(self.manual), '第二个任务', enabled=False)
        self.ran = []
        for task in (self.manual, self.other):
            task.run = lambda task=task: self.run_until_disabled(task)
        self.executor.onetime_tasks.append(self.other)

    def run_until_disabled(self, task):
        self.ran.append(task)
        while True:
            task.sleep(.005)

    def start_device(self, initial_refresh_done=False):
        """代替启动游戏、调整窗口和核对身份。"""
        self.starts.append(initial_refresh_done)
        self.during()
        return self.launched and not self.controller._cancelled()

    def press(self, task=None, **kwargs):
        self.controller.start(task, **kwargs)
        handler = self.controller.handler
        self.until(lambda: not (self.controller.starting or handler.task_queue or handler.executing))

    def stop(self, task):
        task.disable()
        self.until(lambda: self.executor.current_task is not task)

    def test_task_start_is_a_full_start_whatever_the_triggers_do(self):
        for blur in (True, False):  # 开启模糊时，current_task 几乎一直是模糊保持
            self.executor.blur_overlay_processor.enabled = lambda: blur
            if blur:
                self.until(lambda: self.executor.current_task is self.pump)
            for count in range(1, 21):
                with self.subTest(blur=blur, count=count):
                    self.press(self.manual)
                    self.assertEqual((len(self.starts), self.refresh.call_count), (count, count))
                    self.until(lambda: len(self.ran) == count)
                    self.stop(self.manual)
            self.starts.clear()
            self.ran.clear()
            self.refresh.reset_mock()

    def test_start_while_a_helper_is_fighting(self):
        self.start_fight()
        self.press(self.manual)
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(self.ran, [])  # 等它打完
        self.fight.clear()
        self.until(lambda: self.ran == [self.manual])

    def test_second_task_only_queues(self):
        self.press(self.manual)
        self.until(lambda: self.ran)
        self.press(self.other)
        self.assertEqual(len(self.starts), 1)
        self.assertTrue(self.other.enabled)
        self.stop(self.manual)
        self.until(lambda: self.ran == [self.manual, self.other])

    def test_task_queued_but_not_running_yet_counts(self):
        """前一个任务刚启用、执行器还停在常驻任务上：不能再启动一次。"""
        self.start_fight()
        self.press(self.manual)
        self.press(self.other)
        self.assertEqual(len(self.starts), 1)
        self.fight.clear()
        self.until(lambda: self.ran == [self.manual])
        self.stop(self.manual)
        self.until(lambda: self.ran == [self.manual, self.other])

    def test_two_quick_clicks_start_once(self):
        go, inside = threading.Event(), threading.Event()
        self.during = lambda: inside.set() or go.wait(5)
        self.controller.start(self.manual, exit_after=True)
        self.assertTrue(inside.wait(5))
        self.controller.start(self.other)
        go.set()
        self.until(lambda: self.manual.enabled and self.other.enabled)
        self.assertEqual((self.manual.exit_after_task, self.other.exit_after_task), (True, False))
        self.until(lambda: self.ran == [self.manual])
        self.stop(self.manual)
        self.until(lambda: self.ran == [self.manual, self.other])
        self.assertEqual(len(self.starts), 1)

    def test_paused_task_is_resumed_without_a_start(self):
        self.press(self.manual)
        self.until(lambda: self.ran)
        self.manual.pause()
        self.press(self.manual)
        self.assertEqual((self.manual.paused, len(self.starts), self.ran), (False, 1, [self.manual]))

    def test_run_bar_start_resumes_a_paused_task_once(self):
        """暂停后点运行栏的「开始」：执行启动步骤，再继续原来的任务，不重新开始，也不丢掉。"""
        self.press(self.manual)
        self.until(lambda: self.ran)
        self.launched = False
        self.executor.pause()
        self.press()
        self.assertEqual((self.executor.paused, self.manual.enabled, self.manual.running), (True, True, True))
        self.launched = True
        self.press()
        self.assertEqual((self.executor.paused, len(self.starts), self.ran), (False, 3, [self.manual]))
        self.assertIs(self.executor.current_task, self.manual)

    def test_run_bar_start_resumes_a_paused_fight(self):
        self.start_fight()
        self.executor.pause()
        self.press()
        self.assertEqual((self.executor.paused, len(self.starts), self.assist.enabled), (False, 1, True))
        self.assertIs(self.executor.current_task, self.assist)

    def test_paused_and_idle(self):
        self.executor.pause()
        self.press(self.manual)
        self.assertEqual(len(self.starts), 1)
        self.until(lambda: self.ran)

    def test_run_bar_and_command_line(self):
        self.press()
        self.assertEqual((len(self.starts), self.ran), (1, []))
        self.press(1)  # -t 2
        self.assertEqual(len(self.starts), 2)
        self.until(lambda: self.ran == [self.other])

    def test_cancel_while_the_game_starts(self):
        for cancel in (lambda: self.controller.cancel_task(self.manual), self.controller.cancel_start):
            self.during = cancel
            self.press(self.manual, exit_after=True)
            self.assertFalse(self.manual.enabled or self.manual.exit_after_task or self.controller.is_task_pending(self.manual))
        self.assertEqual(self.ran, [])
        self.during = lambda: None
        self.press(self.manual)  # 取消的那次要求的「完成后退出」不留到这一次
        self.assertEqual((self.manual.enabled, self.manual.exit_after_task), (True, False))

    def test_exit_after_task_is_kept_only_when_it_runs(self):
        self.launched = False
        self.press(self.manual, exit_after=True)
        self.assertFalse(self.manual.enabled or self.manual.exit_after_task)
        self.launched = True
        self.press(self.manual, exit_after=True)
        self.assertEqual((self.manual.enabled, self.manual.exit_after_task, self.other.exit_after_task), (True, True, False))
        self.manual.exit_after_task = False
        self.press(self.other)  # 下一次开始不带退出
        self.assertFalse(self.other.exit_after_task)

    def test_busy_ignores_triggers_that_only_watch(self):
        self.until(lambda: self.executor.current_task is self.pump)
        self.assertFalse(start_queue.busy(self.executor))
        self.start_fight()
        self.assertTrue(start_queue.busy(self.executor))
        self.fight.clear()
        self.until(lambda: not start_queue.busy(self.executor))
        self.manual._enabled = True
        self.assertTrue(start_queue.busy(self.executor))
        self.manual._enabled = False
        self.until(lambda: self.executor.current_task is not self.manual)
        with acquire_window_lease():
            self.assertTrue(start_queue.busy(self.executor))
        self.assertTrue(start_queue.busy(SimpleNamespace(current_job=object())))

    def test_ok_start_logic_is_unchanged(self):
        source = ''.join(''.join(inspect.getsource(getattr(StartController, name)).split())
                         for name in ('start', 'do_start', '_do_start', '_mark_task_enabled'))
        self.assertEqual(hashlib.sha256(source.encode()).hexdigest()[:16], 'fce3b5e1b59c0a24', OK_CHANGED)


for _name in [name for name in dir(base.ExecutorLoopTests) if name.startswith('test')]:
    setattr(StartQueueTests, _name, None)  # 只借用准备步骤


@base.unittest.skipUnless(base.HAS_OK, '需要 ok-script')
class FramePumpTests(base.unittest.TestCase):
    """开启模糊时一直取帧；关闭时不取，只多取一张让 OK 清除遮挡。叠加处理用 OK 的真实代码。"""

    def setUp(self):
        self.enabled, self.cleared, stopped = True, [], threading.Event()
        stopped.set()  # 不启动后台处理
        self.blur = ok_blur.BlurOverlayProcessor(lambda w, h: [], lambda: self.enabled, None,
                                                 lambda: self.cleared.append(True), stopped)
        with patch.object(pump_module.FramePumpTask, '__init__', lambda task: None):
            self.pump = pump_module.FramePumpTask()
        self.pump.__dict__.update(_executor=SimpleNamespace(blur_overlay_processor=self.blur, trigger_tasks=[self.pump]),
                                  _enabled=True, trigger_interval=0, last_trigger_time=0)

    def wait(self):
        """执行器空闲时等多久才再看一次。"""
        return TaskExecutor.next_trigger_delay(self.pump._executor)

    def test_takes_every_frame_while_blur_is_on(self):
        for visible in (False, True):
            self.blur.set_visible(visible)
            self.assertEqual([self.pump.should_trigger() for _ in range(50)], [True] * 50)

    def test_takes_nothing_while_blur_is_off(self):
        self.enabled = False
        self.assertEqual([self.pump.should_trigger() for _ in range(50)], [False] * 50)
        self.assertLessEqual(self.wait(), .02)  # 开启后很快看到
        self.enabled = True
        self.assertTrue(self.pump.should_trigger())
        self.assertEqual(self.pump.trigger_interval, 0)

    def test_one_more_frame_clears_the_overlay_after_switching_off(self):
        self.blur.set_visible(True)
        self.blur.overlay_active, self.enabled = True, False
        self.assertTrue(self.pump.should_trigger())
        self.blur.next_frame(object())
        self.assertEqual((self.cleared, self.pump.should_trigger()), ([True], False))

    def test_no_blur_area_configured(self):
        self.pump._executor.blur_overlay_processor = None
        self.assertFalse(self.pump.should_trigger())


if __name__ == '__main__':
    base.unittest.main()
