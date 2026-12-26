"""打轴用：看玩家按了哪些键。只读按键状态，不拦截、不发送。"""
import threading
import time
from collections import deque

from src.daily_flow.player_input import PlayerInput

KEYS = {'1': 0x31, '2': 0x32, '3': 0x33, '4': 0x34, 'e': 0x45, 'q': 0x51, 'shift': 0x10, 'lmb': 0x01}
STEP = .008


class Watch:
    """后台线程里轮询，按下和松开各回调一次：pressed(key, now)、released(key, now)。"""

    def __init__(self, pressed, released, read=None, held=None):
        """held：已经记过、还按着的键。不给时，开始时就按着的都不算新按下。"""
        self.pressed, self.released = pressed, released
        self.read = read or self._read
        self.held = {key for key in KEYS if self.read(key)} if held is None else held
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, name='AxisKeys', daemon=True)
        self.thread.start()

    @staticmethod
    def _read(key):
        import win32api
        import win32con
        code = KEYS[key]
        if key == 'lmb' and win32api.GetSystemMetrics(win32con.SM_SWAPBUTTON):
            code = 2  # 系统里左右键对调过：读到的是物理按键
        return bool(win32api.GetAsyncKeyState(code) & 0x8000)

    def _loop(self):
        while not self._stop.wait(STEP):
            now = time.monotonic()
            for key in KEYS:
                down = self.read(key)
                if down and key not in self.held:
                    self.held.add(key)
                    self.pressed(key, now)
                elif not down and key in self.held:
                    self.held.discard(key)
                    self.released(key, now)

    def stop(self):
        self._stop.set()


class Hands(PlayerInput):
    """程序打的时候盯着玩家的手。除了持续操作，按一下切人或技能键也算接管：这一下就改变了打到哪里。

    按过的键连同时刻留着，让开时补记。自动战斗和自动剧情用的 PlayerInput 照旧。"""
    NAMES = {('mouse', 1) if name == 'lmb' else ('key', code): name for name, code in KEYS.items()}

    def __init__(self):
        super().__init__()
        self.keys = deque(maxlen=20)  # 玩家的：(键, 是不是按下, 时刻)
        self.sent = {}                # 助手自己按出去的：键 -> 最近一次的时刻
        self.took = False

    def feed(self, item, now):
        if item.header.type == 1 and not item.header.device and not item.data.keyboard.flags & 1:
            self.sent[self.NAMES.get(('key', item.data.keyboard.key))] = now
        super().feed(item, now)

    def _press(self, key, down, now):
        name = self.NAMES.get(key)
        if name and down != (key in self.held):  # 按住时系统会反复报告按下，只算一次
            self.keys.append((name, down, now))
            self.took |= down and name not in ('shift', 'lmb')
        super()._press(key, down, now)

    def acting(self, now=None):
        return self.took or super().acting(now)
