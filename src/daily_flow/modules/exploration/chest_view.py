"""把画面比较和文字识别合成 chest_open 要的 View（#189）。未接入任何任务。

不判断哪里有箱子、现在是不是大世界页面、提示属于哪个箱子：都由调用方给出，没给就是不知道。
"""
from src.daily_flow.modules.exploration import chest_open, chest_read
from src.daily_flow.modules.exploration.chest_open import Chest, Prompt, State, View
from src.daily_flow.modules.exploration.chest_watch import Watch


class Eyes:
    """open_once 的 recognise，每次调用 open_once 换一个新的，以它收到的第一张画面为基准。

    boxes 是这一刻看得见的全部箱子，target 是目标的序号。page(画面) 只在确认是大世界时返回 WORLD。
    alone 为真表示调用方已确认只有目标在交互范围内：提示固定在一处，自己看不出属于哪个箱子。
    只报目标变了没有、有没有新列表，证明不了打开，所以现在每次都以待核验结束，不清除记录。
    free 为真表示调用方已确认不要钱：读到「开启宝箱」不等于免费。
    """

    def __init__(self, task, boxes, target, *, page, alone=False, free=False):
        self.task, self.boxes, self.target, self.page = task, tuple(boxes), target, page
        self.alone, self.free = alone, free
        self.watch = None

    def __call__(self, frame):
        page = self.page(frame)
        if self.watch is None:
            self.watch = Watch(frame, self.boxes)
            still, same = self.watch.ready, (self.watch.ready,) * len(self.boxes)
            ground = same
        else:
            seen = self.watch.look(frame)
            still, same, ground = seen.still, seen.same, seen.ground
        if page != chest_open.WORLD:
            return View()
        prompt, items = chest_read.read_prompt(frame, self.task), chest_read.read_items(frame, self.task)
        opens = prompt.kind == chest_read.OPEN
        # 「和第一张一样」不等于未开，还须有开箱提示。镜头不能确认时，箱子一个都不报。
        chests = tuple(Chest(box, State.CHANGED if not kept else State.UNOPENED if opens and i == self.target else State.UNKNOWN)
                       for i, (box, kept) in enumerate(zip(self.boxes, same))) if still else ()
        reward, owner = {chest_read.NONE: (chest_open.NONE, None),
                         chest_read.SHOWN: (chest_open.SHOWN, chest_open.LISTED)}.get(items.kind, (chest_open.UNKNOWN, None))
        ask = Prompt(self.target if self.alone is True else None, True, prompt.key.lower(), self.free) if opens else None  # 键盘接口用小写
        return View(page, chests, ask, reward, owner, still, no_prompt=prompt.kind == chest_read.NONE,
                    ground=ground[self.target])
