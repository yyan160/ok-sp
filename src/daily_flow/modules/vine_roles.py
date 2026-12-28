"""Redvine character identity comes from the visible rules, not portrait art."""
import re
from unicodedata import normalize

# 阶段总数来自当前资料库。大厅仍须识别实测的已通关分数，不能凭配置推断解锁。
ROLES = {
    1: ('红蔷薇', 8, ('额外', '秘密线索')),
    2: ('阿芙', 3, ('出牌次数-1',)),
    3: ('劳伦', 3, ('没有人物传闻',)),
    4: ('边沁', 3, ('剩余出牌与弃牌次数', '不再获得额外线索')),
    5: ('尔阁', 3, ('手牌上限+2', '数量上限-1')),
    6: ('库拉蒂', 3, ('26张月亮牌', '26张羽毛牌')),
}


# OCR 常把减号读成其他横线，统一为 '-'。中文「一」只在规则线索的减号位置按减号接受（见 _cue）。
_DASHES = str.maketrans({c: '-' for c in '−－–—‐‑'})


def _compact(text):
    return ''.join(normalize('NFKC', text).split()).translate(_DASHES)


def _cue(cue, text):
    """规则线索匹配。

    带减号的线索（阿芙「出牌次数-1」、尔阁「数量上限-1」）允许 OCR 把减号读成「一」或整个漏读
    （#61），所以「出牌次数1」也算命中；这是有意保留的容差，角色仍须在全部角色中唯一。
    不接受加号、等号、重复符号、多位数（-11、21）或小数（-1.5）；也不接受前面带「剩余」的写法，
    那是牌局内的剩余次数读数，不是角色规则。句末标点不算小数。"""
    if '-' not in cue:
        return cue in text
    pattern = '[-一]?'.join(re.escape(part) for part in cue.split('-'))
    return re.search('(?<!剩余)' + pattern + r'(?![0-9]|[.,][0-9])', text) is not None


LOCKED_HINTS = ('知名度', '通关红蔷薇', '未解锁', '解锁条件', '解锁后')
_ROMAN_MAP = {'Ⅰ': 'I', 'Ⅱ': 'II', 'Ⅲ': 'III', 'Ⅳ': 'IV', 'Ⅴ': 'V',
              'Ⅵ': 'VI', 'Ⅶ': 'VII', 'Ⅷ': 'VIII', '|': 'I', 'l': 'I', '1': 'I'}


def is_locked_hint(text):
    compact = _compact(text or '')
    return bool(compact) and any(hint in compact for hint in LOCKED_HINTS)


def role_from_rules(rules):
    text = _compact(rules)
    found = [role for role, (_, _, cues) in ROLES.items()
             if all(_cue(s, text) for s in cues)
             and (role != 1 or re.search(r'10(?:条|则)秘密线索', text))]
    return found[0] if len(found) == 1 else None


def role_from_name(text):
    compact = _compact(text or '')
    found = [role for role, (name, _, _) in ROLES.items() if name in compact]
    return found[0] if len(found) == 1 else None


def carousel_progress(text):
    # 已通关数为 0 时 OCR 可能读成字母 O 或「〇」（#61）；分母仍须是数字并与角色关卡总数一致。
    # 真实的 3/3 若被读成 O/3 会得到 0/3。单帧不足以操作：切角色要连续两帧同一读数，
    # 进入挑战要稳定帧加点击前复核帧读到同一进度（same_entry_action 比较 chapter_progress）。
    m = re.fullmatch(r'已通关([0-8Oo〇])/([1-8])', _compact(text))
    if m:
        won, total = (0 if g in 'Oo〇' else int(g) for g in m.groups())
        if won <= total:
            return won, total
    return None


def parse_ongoing_run(text):
    """独立解析轮播页「进行中」牌局状态；绝不把牌局回合数当作角色关卡进度。"""
    compact = _compact(text or '')
    if not compact or '进行中' not in compact:
        return None
    m = re.search(r'进行中[:：]?(?:.*?(?:难度)([IVXⅠⅡⅢⅣⅤⅥⅦⅧ|l]{0,4}))?([0-9]{1,2})/([0-9]{1,2})', compact)
    if not m:
        return None
    raw_diff, cur_s, total_s = m.groups()
    cur, total = int(cur_s), int(total_s)
    if not (1 <= cur <= total <= 99):
        return None
    diff = None
    if raw_diff:
        diff = ''.join(_ROMAN_MAP.get(ch, ch) for ch in raw_diff)
    return {
        'difficulty': diff,
        'round': (cur, total),
        'owner_role': role_from_name(compact),
        'raw': text,
    }


def assess_carousel(role, status_text, *, unlocked, ongoing_owner=None, selected_status=False):
    """统一评估 6 个角色的轮播页状态，分开产出角色解锁、关卡进度与进行中牌局归属。"""
    if role not in ROLES:
        return {
            'role': None, 'chapter': None, 'name': None, 'unlocked': False,
            'chapter_progress': None, 'ongoing_run': None,
            'action': 'invalid', 'reason': '未识别当前红藤角色规则',
        }
    name, cap, _ = ROLES[role]
    chapter = (role, cap)
    if not unlocked or is_locked_hint(status_text):
        return {
            'role': role, 'chapter': chapter, 'name': name, 'unlocked': False,
            'chapter_progress': None, 'ongoing_run': None,
            'action': 'locked', 'reason': f'当前选中角色「{name}」尚未解锁，未进入挑战',
        }
    ongoing = parse_ongoing_run(status_text)
    if ongoing is not None:
        owner = ongoing['owner_role'] if ongoing['owner_role'] is not None else ongoing_owner
        # 只信轮播挑战按钮自身的进度行。该界面在未完成牌局的角色 ID
        # 等于当前角色 ID 时才呈现此格式；活动入口的账号级进度不适用。
        if (owner is None and selected_status
                and re.fullmatch(r'进行中:?难度[IVX|l]{0,4}[0-9]{1,2}/[0-9]{1,2}',
                                 _compact(status_text))):
            owner = role
        run_info = dict(ongoing, owner_role=owner)
        diff_part = f"难度 {run_info['difficulty']} " if run_info['difficulty'] else ''
        desc = f"{diff_part}{run_info['round'][0]}/{run_info['round'][1]}"
        if owner == role:
            return {
                'role': role, 'chapter': chapter, 'name': name, 'unlocked': True,
                'chapter_progress': None, 'ongoing_run': run_info,
                'action': 'resume', 'reason': f'已确认同角色「{name}」进行中旧局（{desc}），按续局处理',
            }
        if owner is not None:
            owner_name = ROLES[owner][0] if owner in ROLES else f'角色{owner}'
            return {
                'role': role, 'chapter': chapter, 'name': name, 'unlocked': True,
                'chapter_progress': None, 'ongoing_run': run_info,
                'action': 'owner_mismatch',
                'reason': f'当前选中角色「{name}」与进行中牌局（{desc}，归属「{owner_name}」）不一致；不盲点也不自动放弃旧局',
            }
        return {
            'role': role, 'chapter': chapter, 'name': name, 'unlocked': True,
            'chapter_progress': None, 'ongoing_run': run_info,
            'action': 'owner_unknown',
            'reason': (f'已识别角色「{name}」（已解锁）与进行中牌局（{desc}），'
                       f'但缺少进行中牌局归属角色证据且未见该角色「已通关 x/{cap}」进度；'
                       f'不盲点也不自动放弃旧局'),
        }
    progress = carousel_progress(status_text)
    if progress is not None:
        won, total = progress
        if won <= total and (cap is None or cap == total):
            return {
                'role': role, 'chapter': (role, total), 'name': name, 'unlocked': True,
                'chapter_progress': progress, 'ongoing_run': None,
                'action': 'enter', 'reason': '',
            }
    return {
        'role': role, 'chapter': chapter, 'name': name, 'unlocked': True,
        'chapter_progress': None, 'ongoing_run': None,
        'action': 'invalid', 'reason': f'角色「{name}」右下进度文本未通过核验',
    }


def chapter_from_carousel(rules, progress):
    role = role_from_rules(rules)
    seen = carousel_progress(progress)
    if role is None or seen is None:
        return None
    won, total = seen
    expected = ROLES[role][1]
    return (role, total) if won <= total and (expected is None or expected == total) else None


def chapter_from_stage(rules, previous=None):
    role = role_from_rules(rules)
    if role is None or (previous is not None and previous[0] != role):
        return None
    total = ROLES[role][1] if previous is None else previous[1]
    return (role, total) if type(total) is int and 1 <= total <= 8 else None


AUTO_ROLE_OPTION = '通关后切换下一位已解锁角色'


def next_role_arrow(frame):
    """用可见右箭头形状定位。没有箭头就不返回预设坐标。"""
    import cv2
    import numpy as np
    if getattr(frame, 'shape', ())[:2] != (1080,1920):
        return None
    # 上游运行坐标和另一套公开回放模板均落在此处；不带用外部游戏图片。
    left, top = 1824, 507
    roi = cv2.cvtColor(frame[top:558,left:1875,:3],cv2.COLOR_BGR2GRAY)
    small = cv2.resize(roi,(34,34),interpolation=cv2.INTER_AREA)
    found=[]
    for strength in (174, 166):
        _,labels,stats,centers=cv2.connectedComponentsWithStats((small>=strength).astype(np.uint8),connectivity=8)
        for i,(x,y,w,h,size) in enumerate(stats[1:],1):
            if not (6<=w<=13 and 7<=h<=14 and 17<=size<=62):
                continue
            if x<4 or y<4 or x+w>30 or y+h>30:
                continue
            glyph=labels[y:y+h,x:x+w]==i
            rr,cc=np.where(glyph)
            row_lengths=glyph.sum(axis=1)
            edge = [int(cc[rr==j].max()) for j in range(h)]
            mid = slice(h//3,(2*h)//3+1)
            if (row_lengths[mid].max() >= 4
                    and max(edge[mid])-max(edge[0],edge[-1]) >= 3
                    and row_lengths[0] <= 3 and row_lengths[-1] <= 3
                    and small[y:y+h,x:x+w][~glyph].mean() < 140):
                center = (left+round(1.5*(x+w/2)),top+round(1.5*(y+h/2)))
                if 1831<=center[0]<=1863 and 519<=center[1]<=547:
                    found.append(center)
        if found:
            return found[0] if len(found)==1 else None
    return None


def same_arrow(before, after):
    """两眼看到的是不是同一个右箭头。落点按亮度定，画面稍亮稍暗就差一个像素，相差 3 个像素以内算同一处。"""
    return bool(before and after and max(abs(before[0]-after[0]), abs(before[1]-after[1])) <= 3)


def same_entry_action(before, after):
    if any(before.get(key) != after.get(key)
           for key in ('page', 'label', 'chapter', 'chapter_progress', 'resuming')):
        return False
    old, new = before.get('click'), after.get('click')
    if before.get('page') == 'challenge':
        if not (old and new and abs(old[0] - new[0]) <= 3 and abs(old[1] - new[1]) <= 2):
            return False
    elif old != new:
        return False
    a, b = before.get('ongoing_run'), after.get('ongoing_run')
    if not a or not b:
        return a == b
    # OCR 原串不稳定：同角色同回合的罗马数字可能有一帧漏读。
    # 两帧都读到但难度不同，则仍拒绝派发。
    return bool(a.get('owner_role') is not None
                and a.get('owner_role') == b.get('owner_role')
                and a.get('round') == b.get('round')
                and (not a.get('difficulty') or not b.get('difficulty')
                     or a['difficulty'] == b['difficulty']))


class RoleAdvance:
    def __init__(self):
        self.arm = None
        self.waiting = None
        self.after = None
        self.visited = set()
        self.since = None

    def propose(self, state, point, now):
        chapter = state.get('chapter')
        progress = state.get('chapter_progress')
        if (state.get('page') != 'challenge' or chapter is None or progress is None
                or tuple(progress) != (chapter[1],chapter[1]) or not point
                or chapter[0] in self.visited or chapter[0] >= max(ROLES)):
            self.arm = None
            return None
        if self.since is None:
            self.since=now
        candidate=(chapter,point)
        previous,self.arm=self.arm,candidate
        return candidate if previous and previous[0] == chapter and same_arrow(previous[1], point) else None

    def dispatch(self, chapter, now):
        self.visited.add(chapter[0])
        self.waiting=chapter
        self.since=now
        self.after=None
        self.arm=None

    def observe(self,state):
        chapter = state.get('chapter')
        progress = state.get('chapter_progress')
        expected = self.waiting[0]+1 if self.waiting else None
        if (state.get('page')!='challenge' or chapter is None
                or chapter[0]!=expected or chapter[0] in self.visited):
            self.after=None
            return None
        if progress is not None and 0 <= progress[0] <= progress[1] == chapter[1]:
            candidate = (chapter, 'progress', progress)
        elif (state.get('resuming') and state.get('role_unlocked')
              and (run := state.get('ongoing_run')) and run.get('owner_role') == chapter[0]
              and run.get('round')):
            candidate = (chapter, 'resume', run['round'])
        else:
            self.after=None
            return None
        previous,self.after=self.after,candidate
        if previous==candidate:
            self.waiting = self.after = self.since = None
            return chapter
        return None
