"""从认得的页面一页页退回大世界。一键日常接着跑别的任务时用：上一个任务做完，停在哪一页都有可能。

只认四种画面：大世界（到了）、主菜单（按一次 Esc）、有标题而且右上角是金色叉号或返回箭头的页面（点它）、
咖啡和红藤的结算页（点左边的「退出」，不碰「重新挑战」和要花行程的「领取奖励」）。
每一步都要连着两张新画面认出来才动，画面换了才算这一步做成。认不出就停下，不连着盲按 Esc，也不点别的按钮。"""
from src.daily_flow.modules.bounty import BountyRun
from src.daily_flow.modules.hotel_entry import _ocr_boxes, _text
from src.daily_flow.modules.hotel_free import CORNER, HEADER, _button
from src.daily_flow.modules.reward_ui import HOME, MENU

PAGES = 6       # 旅馆的层级页 → 大厅 → 大世界，两三页就到；再多就是在原地打转
LOADING = 25    # 走出旅馆、咖啡店要读盘，最多等这么多秒
BUTTONS = 430, 955, 1500, 1024      # 结算页最下面那一排按钮
RESULT = '结算页'


def leave_button(frame, task):
    """结算页左边「退出」的位置。同一排还有「重新挑战」才算，别的页面上单独的「退出」不点。"""
    words = {text: center for text, center, _ in _ocr_boxes(frame, task, *BUTTONS)}
    found = [words[text] for text in ('退出', '跳过并退出') if text in words]
    if len(found) == 1 and '重新挑战' in words and found[0][0] < words['重新挑战'][0]:
        return found[0]


class HomeRun(BountyRun):
    """等画面、点击和窗口短暂失焦的处理都沿用自动悬赏的做法。"""
    NAME, KEY = '退回大世界', 'home'

    def __init__(self, task, native, lease, journal, leave=True):
        """leave：停在结算页时要不要点「退出」。没领的奖励退出后就没了，上一个任务没有正常结束时留给用户处理。"""
        super().__init__(task, native, lease, journal, None)
        self.leave, self.exit = leave, None     # exit：结算页上「退出」在哪

    def place(self, frame):
        """大世界、主菜单、（叉号还是返回箭头，标题）或结算页。都不是时为 None。"""
        page = self.task.main_page(frame, 'detective')
        if page:
            return page
        # 大世界里右上角的图标偶尔也像叉号，那里左上角是小地图，读不出标题。
        kind = _button(frame)
        title = _text(frame, self.task, HEADER) if kind else ''
        if len(title) >= 2:
            return kind, title
        self.exit = leave_button(frame, self.task) if self.leave and not kind else None
        return RESULT if self.exit else None

    def run(self):
        here = self.wait(self.place, LOADING, '没有认出能退回大世界的画面')
        for _ in range(PAGES):
            if here == HOME:
                return
            step = ((lambda: self.native.send_reward_esc(self.guard)) if here == MENU
                    else lambda: self.click('back', self.exit if here == RESULT else CORNER))
            here = self.act(step, lambda frame: self.place(frame) == here,
                            lambda frame: at if (at := self.place(frame)) != here else None, '没有退回大世界', seconds=LOADING)
        raise RuntimeError('退了几页还没有回到大世界')
