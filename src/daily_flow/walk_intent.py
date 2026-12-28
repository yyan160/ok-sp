"""走路时的一次动作和角度换算。找门和跟标记各自决定下一步。"""
from dataclasses import dataclass

TURN = 'turn'            # 松键，按 step 横移鼠标转视角，右为正
WALK = 'walk'            # 按住 W 往前走，边走边看新画面，最多 seconds 秒
JUMP = 'jump'            # 按着 W 短按空格，step 是先转多少度
STEP = 'step'            # 离目标近或取帧慢：按 W 走 seconds 秒，松键再看
SIDE = 'side'            # 松键，按 step 下 D 横着挪开，负数按 A
LOOK = 'look'            # 松键，等下一张新画面
ARRIVED = 'arrived'
STOP = 'stop'            # 松键并放弃，reason 说明原因


@dataclass(frozen=True)
class Intent:
    action: str
    reason: str
    step: int = 0                # TURN、WALK：横移量；JUMP：偏转角度；SIDE：挪几下
    seconds: float = 0.          # WALK、STEP、JUMP：最多按住 W 多久

    @property
    def release(self):
        """执行前须松开 W。"""
        return self.action not in (WALK, JUMP)


def stop(reason):
    return Intent(STOP, reason)


def wrap(angle):
    return (angle+180) % 360-180
