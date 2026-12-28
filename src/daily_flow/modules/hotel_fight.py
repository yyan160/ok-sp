"""旅馆房间里的限时战斗：旅馆自己的开关、识别补充和战后页面，由 RoomPlayer 交给公共战斗。"""
from unicodedata import normalize

import numpy as np
from src.daily_flow.modules import combat, fight_icon, finisher, hotel_door, hotel_special, hotel_support
from src.daily_flow.ocr import read_region_words as _read
from src.resolution import source_size

DODGE = 'Shift 闪避（时缓中央提示）'
HUD_TIMEOUT = '旅馆战斗画面未恢复，已松键，未确认战斗结果'


def extra_e_key(frame, find, fallback=None):
    """首战只补查 720p 小图。战斗中还可用原有的字形和键框识别。"""
    if source_size() == (1280, 720):
        if fight_icon.cleared(frame):
            return None
        # 720p 放大后，整块键帽连边框常只有 0.65。用同尺寸实录的字母内部再核对一次。
        small = find('e_small', 1740, 870, 1855, 928, .90)
        if small:
            return small
    if fallback:
        return fallback(frame)


def read_dodge(frame, task):
    """在已有中央化解提示附近查找上下对齐的 Shift 和闪避，忽略右侧常驻键位。"""
    import cv2
    crop = frame[664:790, 880:1040, :3]
    # 先检查中央两行是否都有浅色文字笔画。普通场景无需逐帧跑文字检测。
    gray = cv2.cvtColor(crop[:, 40:120], cv2.COLOR_BGR2GRAY)
    strokes = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, np.ones((7, 7), np.uint8))
    ink = (strokes > 45) & (gray > 145)
    if min(ink[20:56].sum(), ink[56:94].sum()) < 24:
        return False
    zoom = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    words = sorted(task.ocr(frame=zoom, threshold=.85, log=False, screenshot=False) or (), key=lambda w: w.y)
    if [''.join(normalize('NFKC', w.name).split()).casefold() for w in words] != ['shift', '闪避']:
        return False
    (x, y), (u, v) = (w.center() for w in words)
    return (abs(x-160) <= 28 and abs(u-160) <= 28 and abs(x-u) <= 20
            and 42 <= y <= 122 and 106 <= v <= 190 and 32 <= v-y <= 100)


class RoomPlayer(combat.Player):
    """只打有倒计时的战斗。外层先核实简化模式，追击交给游戏。"""
    place, quick, frame_limit, gave_up = '旅馆', True, .25, HUD_TIMEOUT

    def __init__(self, boss=None, task=None, support=None):
        """boss 核对首领房的目标行。平时只用来认是不是在打；开打时给出 task，才按设置读闪避。"""
        prompts, self.boss, self.dodge = {}, boss, False
        self.support = None
        if task is not None:
            config, features = task.config, task.executor.feature_set
            self.support = support or hotel_support.Support(config)
            if not all(features.feature_exists('sp_auto_'+k) for k in combat.HUD_NEEDS):
                raise RuntimeError('缺少本地限时战斗模板')
            self.dodge = config.get(DODGE, config.get(combat.OPTIONAL['dodge'])) is True
            local = self.dodge and features.feature_exists('sp_auto_combat_dodge_prompt')
            if self.dodge:
                task.info_set('闪避提示', '本地预警模板或中央提示' if local else '随包模板，文字识别补充')
            prompts = combat.prompt_regions(features, {**config, combat.OPTIONAL['dodge']: local})
        super().__init__(prompts)

    def options(self, task):
        config = super().options(task)
        if self.support is None:
            config = {**config, '大招 Q': False, '技能 E': False}
        return {**config, combat.SINGLE: False, combat.FINISH: False, combat.OPTIONAL['dodge']: self.dodge}

    def step(self, frame, task, hit, now=None):
        if now is not None:
            hotel_special.check_settlement(frame, task)
        state = super().step(frame, task, hit, now)
        if not self.support or not self.support.enabled or now is None:
            return state
        active = state['page'] == 'combat' and not state.get('bridged')
        reading = hotel_support.read(frame) if active else None
        key = self.support.observe(task, now, reading)
        if not key or state['parry'] or state['dodge']:
            return state
        # 关掉自动防御、追击，也不能抢这些提示。目标计数到齐时轮盘可能还没消失。
        parry, dodge = self._switches(task)
        if (not parry and combat.center_parry(hit) or not dodge and (combat.center_dodge(hit) or read_dodge(frame, task))
                or fight_icon.cleared(frame) or finisher.find(frame)):
            return state
        return dict(state, tap=combat.Attack(key, f'{key} 号支援技'), wheel=reading)

    def tap_sent(self, task, state, now):
        self.support.sent(task, now, state['wheel'])

    def extra(self, name, frame, task, find):
        if name == 'clock':
            # 倒计时常被火光、闪光或伤害数字盖住一下。这一场已经认过倒计时，
            # 目标行的交叉剑还在、数字也没到齐，就仍在打，E 键和右侧按键照常核对。
            return self.begun and fight_icon.visible(frame) and not fight_icon.cleared(frame)
        if name == 'objective':
            return self.boss and self.boss(frame)
        if name == 'dodge':
            return read_dodge(frame, task)
        if name == 'e_key':
            return extra_e_key(frame, find, fight_icon.e_key)
        return super().extra(name, frame, task, find)

    def handoff(self, frame, task):
        """仅提示外层重新采样。战斗横幅、选卡标题都不能证明整趟旅馆已通关。"""
        seen = ('战斗胜利横幅' if _read(frame, task, 790, 225, 1160, 373) == ('战斗胜利',) else
                '战斗失败提示' if _read(frame, task, *hotel_special.BATTLE_TITLE) == ('战斗失败',) else
                '战后选卡标题' if _read(frame, task, 1345, 29, 1479, 87) in (('查看催化剂',), ('查看礼宾卡',)) else
                '纪念品选择标题' if _read(frame, task, *hotel_special.ROOM_TITLE) == ('纪念品选择',) else
                '交互后结算本局提示' if hotel_special.checkout_prompt(frame, task) else
                '旅馆房号和选门提示' if hotel_door.room_prompt(frame, task) else None)
        if seen:
            return f'看到{seen}，已松键，交回旅馆复核'
