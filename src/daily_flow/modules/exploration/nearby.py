"""玩家自己走到普通宝箱前停稳后，答一次「可以处理」，否则写明原因（#875）。只读，不发送输入。常驻入口是 AssistTask.NearbyAssist。

只用于 1920×1080 的归一化画面。调用方须知道：
- 答「可以」只说明停稳在唯一的 F「开启宝箱」提示前，不说明免费，也说明不了是哪一个箱子
- 每处只答一次，答完就算用掉。此刻还不能动手（例如玩家没松手）时传 hold，照常核对但不答
- 一直用同一个对象，切换开关时也不要重建：答过哪里只记在这里，重启程序后就没有了
- 走开的路上也要接着送画面，否则不知道玩家离开过
- 离开的依据是提示没了，而且小地图转到任何方向都和答的时候对不上。走开又回来算新的一次；
  挨得很近的另一只箱子可能不会答；原地不动但小地图整个换了样子，会误当成离开
"""
from dataclasses import dataclass
from math import inf

import cv2
import numpy as np

from src.daily_flow import key_vision
from src.daily_flow.modules.exploration import chest_read, chest_watch, step_scene

STOP = 'nearby'  # 只用来让 read_scene 核对提示，不代表认出了哪个箱子
STILL_SECONDS, FRAMES = .5, 3  # 没动而且提示都确认过的画面，从第一张起满这么久、至少这么多张
GAP = 1.  # 两张画面相隔超过它，中间发生过什么不知道，重新计数
LEFT_SECONDS = .5  # 没有提示、也不在原处，连续满这么久、至少 FRAMES 张才算离开
# 小地图转到最像的方向后的相关系数。录像里原地转镜头一整圈不低于 .82，走开后停下不高于 .57（近处）。
SAME_SPOT, STEADY_MAP = .6, .9
PATIENCE, PAUSE = 3, 1.  # 认字一次约 0.2 秒。连着这么多次都没通过，之后每隔这么多秒才再认一次
KEPT = .5  # 至少一半街景小块留在原位；录像里站定时不低于 .54。挪出搜索范围和被人物挡住分不清，都只算没留住
SIZE, REACH = chest_watch.PATCH, chest_watch.REACH
# 只看得出动没动，不要求花纹独一无二，所以比 Watch 便宜得多。位置固定，避开不随镜头移动的界面。
PATCHES = tuple((x, y) for y in range(0, 1080 - SIZE, 2 * SIZE) for x in range(0, 1920 - SIZE, 2 * SIZE)
                if not any(x < r and x + SIZE > a and y < b and y + SIZE > c for a, c, r, b in chest_watch.NO_MARKS))


@dataclass(frozen=True)
class Answer:
    stopped_at_chest_price_unknown: bool = False  # 可以处理这一处；要不要钱没有核对，调用方另行确认
    reason: str = ''  # 上一项为假的原因

    def __bool__(self):
        raise TypeError('请读 stopped_at_chest_price_unknown')  # 否则「不处理」也会被当成真


def _still(first, gray):
    """街景与基准相比留在原位（误差 1 像素）。散不散沿用 Watch 的标准，总数要过半，比 Watch 严；看不清时也不算。"""
    seen, placed, moved = [0] * 4, [0] * 4, 0
    for x, y in PATCHES:
        part = first[y:y + SIZE, x:x + SIZE]
        if part.std() < 2 * chest_watch.CONTRAST:
            continue
        quarter = (2 * x + SIZE > 1920) + 2 * (2 * y + SIZE > 1080)
        seen[quarter] += 1
        left, top = max(0, x - REACH), max(0, y - REACH)
        area = gray[top:y + SIZE + REACH, left:x + SIZE + REACH]
        _, score, _, (column, row) = cv2.minMaxLoc(cv2.matchTemplate(area, part, cv2.TM_CCOEFF_NORMED))
        if score >= chest_watch.ALIKE:
            here = max(abs(left + column - x), abs(top + row - y)) <= 1
            placed[quarter] += here
            moved += not here
    held = sum(n >= max(chest_watch.MIN_EACH, chest_watch.STILL_SHARE * all_) for n, all_ in zip(placed, seen))
    return (sum(placed) >= max(chest_watch.MIN_PATCHES, KEPT * sum(seen))
            and held >= chest_watch.MIN_QUARTERS and moved <= chest_watch.MOVED_SHARE * sum(placed))


def _around(frame):
    """小地图按方向展开，每行一度。去掉中间的箭头和边上的细圈。"""
    crop, outer = step_scene.minimap(frame), int(step_scene.SPEC.outer)
    polar = cv2.warpPolar(crop, (outer, 360), (outer, outer), outer, cv2.WARP_POLAR_LINEAR)
    return polar[:, int(step_scene.SPEC.inner) + 1:-4]


def _alike(spot, other):
    """小地图随镜头转、以玩家为中心：同一处转到某个方向总能对上，换了地方就不行。"""
    return cv2.matchTemplate(np.vstack([other, other[:-1]]), spot, cv2.TM_CCOEFF_NORMED).max()


class Nearby:
    """task 为 OK 任务（用它的 in_world、ocr 和模板）。"""

    def __init__(self, task):
        self.task = task
        self._time, self._sample = -inf, None  # 上一张新画面
        self._run = None  # 连续的证据。答过之前为 (基准灰度图, 基准小地图, 首张确认过的时间, 张数)，答过之后为没有提示的 (起始时间, 张数)
        self._spot = None  # 答过的那一处的小地图；确认离开后清空
        self._failed, self._again = 0, -inf  # 连着几次认字没通过，什么时候可以再认

    @property
    def answered(self) -> bool:
        """这一处答过，还没确认玩家离开。"""
        return self._spot is not None

    def _read(self, frame, now, target=None):
        """认字核对现场。通过时返回 ''，否则返回原因。"""
        if now < self._again:
            return '刚才没看清，稍后再核对'
        scene = step_scene.read_scene(frame, self.task, stop_id=target, key='F' if target else None)
        if scene.clear and scene.target == target:
            self._failed = 0
            return ''
        self._failed += 1
        if self._failed >= PATIENCE:
            self._again = now + PAUSE
        return scene.reason or '没有开箱提示'

    def look(self, frame, now, *, hold=False) -> Answer:
        """frame 为归一化画面，now 为它的单调时间（秒）。识别出错照常抛出，证据作废。"""
        run, self._run = self._run, None  # 这一眼完全通过才放回去，其余的返回和异常都重新计数
        if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8 or frame.ndim != 3
                or frame.shape[:2] != (1080, 1920) or frame.shape[2] < 3):
            return Answer(reason='画面尺寸或格式不对')
        sample = frame[::8, ::8, :3].copy()  # 复制：有的截图方式会原地改写同一块内存
        if not now > self._time or np.array_equal(sample, self._sample):
            self._run = run
            return Answer(reason='画面没有更新')
        if now - self._time > GAP:
            run = None
        self._time, self._sample = now, sample
        if self._spot is not None:
            return Answer(reason=self._leaving(frame, now, run))
        reason = self._stopping(frame, now, run)
        if not reason and hold:
            reason = '已停稳，调用方暂时不能动手'
        if not reason:
            self._run, self._spot = None, _around(frame)
        return Answer(not reason, reason)

    def _stopping(self, frame, now, run):
        if not chest_read.plain_icon(frame):  # 最便宜，没有提示时到此为止
            return '没有看到普通开箱图标'
        if not key_vision.f_prompt(frame):
            return '没有看清 F 键'
        gray, around = cv2.cvtColor(frame[:, :, :3], cv2.COLOR_BGR2GRAY), _around(frame)
        if run is None or not _still(run[0], gray):
            self._run = gray, around, None, 0  # 换这一张作基准，走动时不必识别文字；它的提示没核对过，不计时
            return '还没停稳，或看不清画面有没有动'
        first, spot, since, count = run
        if reason := self._read(frame, now, STOP):
            return reason
        if around.std() < chest_watch.CONTRAST or not _alike(spot, around) >= STEADY_MAP:
            return '小地图没有内容或正在变，答过后无法确认离开'
        since = now if since is None else since
        self._run = first, spot, since, count + 1
        return '' if count + 1 >= FRAMES and now - since >= STILL_SECONDS else '正在核对是否停稳'

    def _leaving(self, frame, now, run):
        around = _around(frame)
        if around.std() < chest_watch.CONTRAST:
            return '这一处已经答过，小地图没有内容，不能确认离开'
        if _alike(self._spot, around) >= SAME_SPOT:  # 站着不走时到此为止
            return '这一处已经答过，玩家还没离开'
        if key_vision.f_prompt(frame):  # 看到按键图就不必认字
            return '这一处已经答过，不能确认离开：还有交互提示'
        if reason := self._read(frame, now):  # 任何提示、读不准或不是大世界都不算
            return f'这一处已经答过，不能确认离开：{reason}'
        since, count = run or (now, 0)
        if count + 1 < FRAMES or now - since < LEFT_SECONDS:
            self._run = since, count + 1
            return '这一处已经答过，正在确认离开'
        self._spot = None
        return '没有开箱提示'
