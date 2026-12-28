"""月卡弹窗：买了月卡时，每个游戏日第一次进入大世界会出现。卡面上方写「剩余天数:23」，下方写「点击领取」。
领取后卡面翻开，下方换成「点击空白区域关闭」，停在这一页等玩家关掉。

连续两张新画面都认出、按下前再认一次，才点「点击领取」，领完再点空白处关闭。两页每次启动各最多点一次。
弹窗还在不能说明没有到账。5 秒后仍确认是同一页，就按一次 Esc，之后只等大世界或主菜单。
认不出的画面不碰。
"""
import time
from unicodedata import normalize

from src.daily_flow.ocr import blank_hint, read_region_words
from src.daily_flow.reconnect import task_clock

DAYS, BUTTON = (800, 262, 1140, 345), (870, 815, 1050, 885)  # 两处文字所在的区域，坐标为 1920×1080
CLAIM = '领取月卡', (960, 850)
CLAIMED = '关闭月卡弹窗', (960, 910)  # 已经领过，点文字下方的空白处
TRIES = 3     # 「已获得」最多尝试关闭几次
RETRY = 5.0   # 输入后等画面变化
WAIT = 45.0   # 认出弹窗后，最多再等这么久回到大世界或主菜单
STUCK = '点击领取月卡后，未确认返回大世界或主菜单，任务没有开始。请在游戏里核对领取结果，回到大世界后再启动任务。'


class _Changed(Exception):
    """按下前画面已经变了，没有点击。"""


class MonthlyCard:
    """一次任务启动里的月卡弹窗。本机启动和子会话的标题进入共用识别和点击次数。"""

    def __init__(self, task):
        self.task = task
        self.now = task_clock(time.monotonic)
        self.sent = {}        # 点过的地方：(次数, 什么时候可以再点)
        self.days = None      # 领取前最后一次认出的剩余天数
        self.esc_until = None  # 按 Esc 后只等返回，不再输入
        self.previous = None  # 上一张画面认出的
        self.until = None     # 认出弹窗后，启动最多等到什么时候

    def target(self, frame, boxes=None):
        """(要做的事, 位置)：弹窗上的「点击领取」；点过之后出现「已获得」时，是关掉它的空白处。其他画面返回 None。

        boxes 是整张画面已经认过的文字，没有时只认那两小块。"""
        from ok.task.exceptions import FinishedException, TaskDisabledException

        def words(*area):
            if boxes is None:
                return ''.join(read_region_words(frame, self.task, *area))
            left, top, right, bottom = area
            return ''.join(''.join(normalize('NFKC', box.name).split()) for box in boxes
                           if left <= box.x + box.width / 2 < right and top <= box.y + box.height / 2 < bottom)
        try:
            if self.sent:  # 不是自己点出来的「已获得」不关
                from src.daily_flow.modules.pc_ui import read_pc
                from src.daily_flow.modules.reward_ui import CLOSE
                close = read_pc(frame, self.task, self.task.executor.feature_set, 'roam').target(CLOSE)
                if close:
                    return '关闭「已获得」', close.point
            text = words(*DAYS)
            days = ''.join(char for char in text if char.isdigit())
            if '剩余天数' not in text or not days:
                return None
            below = words(*BUTTON)
            target = CLAIM if below == '点击领取' else CLAIMED if blank_hint(below, '点击空白区域关闭') else None
            if target is None:
                return None
            if self.days is not None and days != self.days:
                if not self.sent:
                    self.days = None  # 按下前换了画面，重新认两张
                return None
            self.days = days
            return target
        except (FinishedException, TaskDisabledException):
            raise
        except Exception:  # 识别出错按没认出处理
            return None

    def waiting(self):
        """任务开始前读一张画面，看弹窗是不是已经挡着。读不到画面时照常开始，由任务自己说明。"""
        from ok.task.exceptions import FinishedException, TaskDisabledException
        from src.resolution import normalize_frame
        try:
            return self.target(normalize_frame(self.task.next_frame()))
        except (FinishedException, TaskDisabledException):
            raise
        except Exception:
            return None

    def after_esc(self):
        if self.esc_until is None:
            return False
        if self.now() >= self.esc_until:
            raise RuntimeError(STUCK)
        return True

    def ready(self, target):
        """这一处现在能不能点。刚点过的先等画面变化；试满次数还在就停止。"""
        count, again = self.sent.get(target, (0, 0.))
        if self.now() < again:
            return False
        if count >= TRIES:
            raise RuntimeError(STUCK)
        return True

    def press(self, driver, target, guard):
        """按下前画面变化会中断输入，只有发出后才登记。"""
        if target in (CLAIM, CLAIMED) and target in self.sent:
            driver.send_reward_esc(guard)
            self.esc_until = self.now() + RETRY
            return '月卡弹窗还在，已按 Esc'
        driver.click_client('monthly_card', target[1], guard)
        count = self.sent.get(target, (0, 0.))[0] + 1
        self.sent[target] = count, self.now() + RETRY
        return target[0] if count == 1 else f'{target[0]}（第 {count} 次）'

    def handle(self, frame, driver, next_frame):
        """本机启动时每张新画面调用一次。返回 True 表示弹窗还挡着，这一轮不用再看别的。"""
        before, target = self.previous, self.target(frame)
        self.previous = target
        if target is None:
            return False
        if self.until is None:
            self.until = self.now() + WAIT
        if target == before and self.ready(target):
            self.previous = None  # 点过以后重新认两张

            def guard():
                driver.check()
                if self.target(next_frame()) != target:
                    raise _Changed
            try:
                self.task.log_info(self.press(driver, target, guard))
            except _Changed:
                pass
        return True
