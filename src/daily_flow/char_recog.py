"""《白银之城》纯视觉角色识别引擎（无输入副作用）。

统一基于 1920×1080 归一化帧，提供四条只读识别通道，供旅馆/深渊/外部策略脚本调用：
1. 选人页左侧 4×5 角色网格识别 (`recognize_roster_grid`)：
   结合左上角元素图标先验 + 20 位官方头像无遮罩快速匹配 + 全局互斥分配，返回每个角色的
   slug、中文名、点击中心 `(cx, cy)`、置信度、元素与可选等级。
2. 旅馆选人页底部 4 槽位识别 (`recognize_hotel_slots`)：
   判断 1~4 号槽位是空槽（`+`）还是已上阵角色及其身份、当前选中高亮槽位。
3. 一排圆形头像识别 (`recognize_heads`)：
   难度登记页右下、催化剂选择页左下都按队伍顺序排着 4 个头像，第一个是主控。
4. 左下角 4 人常驻轮盘识别 (`recognize_wheel`)：
   带去角标圆形掩膜（屏蔽战斗中 `2/3/4` 按键角标与外圈光效），识别 12 点位当前主控及
   2/3/4 号协战位，并支持用已知编队自学习未缓存角色的轮盘模板。
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
from typing import Iterable

import cv2
import numpy as np

from src.daily_flow.char_catalog import BY_ELEMENT, BY_SLUG, ELEMENTS, EXTRA_LOOKS, resolve_character, zh_name
from src.resolution import normalize_frame

DEFAULT_ASSETS_DIR = Path(__file__).resolve().parents[2] / 'assets' / 'chars'
DEFAULT_WHEEL_CACHE_DIR = Path(__file__).resolve().parents[2] / 'configs' / 'char_wheel_cache'

# 1920×1080 实机标定常量 --------------------------------------------------------
# 1. 旅馆「选择角色」左侧 4×5 网格
ROSTER_COLS: tuple[int, ...] = (40, 184, 328, 472)
ROSTER_ROWS: tuple[int, ...] = (122, 288, 454, 620, 786)
ROSTER_CELL_W = 132
ROSTER_CELL_H = 126
ROSTER_LV_H = 30  # 紧贴卡片底部的 Lv.xx 栏高度

# 2. 旅馆「选择角色」底部 4 槽位（主控 + 3 协战）与常用按钮
HOTEL_SLOT_CENTERS: tuple[tuple[int, int], ...] = (
    (726, 892),
    (852, 892),
    (964, 892),
    (1076, 892),
)
HOTEL_CLEAR_BUTTON = (1822, 808)
HOTEL_REGISTER_BUTTON = (1715, 988)

# 3. 按队伍顺序排成一排的 4 个头像：难度登记页右下；催化剂选择页左下
HOTEL_TIER_CENTERS: tuple[tuple[int, int], ...] = (
    (1490, 890),
    (1609, 890),
    (1707, 890),
    (1806, 890),
)
HOTEL_BAR_CENTERS: tuple[tuple[int, int], ...] = (
    (200, 972),
    (322, 972),
    (442, 972),
    (564, 972),
)

# 4. 大世界/旅馆/战斗左下角 4 人常驻轮盘（上=主控，左=2，下=3，右=4）
WHEEL_SLOTS: tuple[tuple[str, int, int, int, bool], ...] = (
    ('active', 196, 800, 34, False),
    ('slot2', 118, 902, 30, True),
    ('slot3', 222, 982, 30, True),
    ('slot4', 296, 882, 30, True),
)

_LEVEL_RE = re.compile(r'Lv\.?\s*(\d{1,3})', re.I)


@dataclass(frozen=True)
class RosterCard:
    row: int
    col: int
    slug: str
    zh_name: str
    element: str
    center: tuple[int, int]
    box: tuple[int, int, int, int]
    score: float
    second_score: float
    element_score: float
    level: int | None = None

    @property
    def margin(self) -> float:
        return self.score - self.second_score

    def to_dict(self) -> dict:
        return {
            'row': self.row,
            'col': self.col,
            'slug': self.slug,
            'zh_name': self.zh_name,
            'element': self.element,
            'center': list(self.center),
            'box': list(self.box),
            'score': round(self.score, 4),
            'margin': round(self.margin, 4),
            'element_score': round(self.element_score, 4),
            'level': self.level,
        }


@dataclass(frozen=True)
class SlotState:
    index: int                     # 0=主控(1号位), 1..3=协战/2..4号位
    center: tuple[int, int]
    occupied: bool
    slug: str | None
    zh_name: str | None
    score: float
    margin: float

    def to_dict(self) -> dict:
        return {
            'index': self.index,
            'center': list(self.center),
            'occupied': self.occupied,
            'slug': self.slug,
            'zh_name': self.zh_name,
            'score': round(self.score, 4),
            'margin': round(self.margin, 4),
        }


@dataclass(frozen=True)
class TeamState:
    active: str | None             # 主控/1号位 slug
    members: tuple[str | None, ...]  # 4 槽位完整顺序
    source: str                    # 'wheel' | 'hotel_tier' | 'hotel_bar' | 'hotel_slots' | 'ocr'
    confidence: float              # 已识别槽位中的最低分
    complete: bool = True          # 有人的槽位是否都认出来了

    def to_dict(self) -> dict:
        return {
            'active': self.active,
            'active_zh': zh_name(self.active) if self.active else None,
            'members': list(self.members),
            'members_zh': [zh_name(m) if m else None for m in self.members],
            'source': self.source,
            'confidence': round(self.confidence, 4),
        }


def _imread_unicode(path: Path) -> np.ndarray | None:
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
        if data.size == 0:
            return None
        return cv2.imdecode(data, cv2.IMREAD_COLOR)
    except OSError:
        return None


def _imwrite_unicode(path: Path, img: np.ndarray) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        ok, buf = cv2.imencode('.png', img)
        if not ok:
            return False
        buf.tofile(str(path))
        return True
    except OSError:
        return False


def _prepare_frame(frame: np.ndarray) -> np.ndarray:
    if frame is None or getattr(frame, 'ndim', 0) != 3 or frame.shape[2] < 3:
        raise ValueError('无效画面帧，需要 BGR 三通道图像')
    norm = normalize_frame(frame)
    return norm[:, :, :3]


def _unique_assign(
    candidates_by_cell: list[dict[str, float]],
    *,
    min_score: float = 0.0,
) -> dict[int, tuple[str, float, float]]:
    """按最高分贪心做全局一对一互斥分配，同时计算次优分。"""
    pairs: list[tuple[float, int, str]] = []
    for idx, scores in enumerate(candidates_by_cell):
        for slug, sc in scores.items():
            if sc >= min_score:
                pairs.append((sc, idx, slug))
    pairs.sort(reverse=True)
    assigned: dict[int, tuple[str, float, float]] = {}
    used: set[str] = set()
    for sc, idx, slug in pairs:
        if idx in assigned or slug in used:
            continue
        others = [v for k, v in candidates_by_cell[idx].items() if k != slug]
        second = max(others) if others else 0.0
        assigned[idx] = (slug, sc, second)
        used.add(slug)
        if len(assigned) == len(candidates_by_cell):
            break
    return assigned


@lru_cache(maxsize=8)
def _circle_mask(size: int, *, radius_ratio: float = 0.43, mask_bottom_left_keycap: bool = False) -> np.ndarray:
    yy, xx = np.ogrid[:size, :size]
    c = (size - 1) / 2.0
    m = ((xx - c) ** 2 + (yy - c) ** 2) <= (size * radius_ratio) ** 2
    if mask_bottom_left_keycap:
        m &= ~((xx < size * 0.36) & (yy > size * 0.60))
    return m.astype(np.uint8) * 255


def _looks(folder):
    """同一角色的不同外观放在一起，原图排在最前面。"""
    found = {}
    for slug in BY_SLUG:
        for name in (slug, *EXTRA_LOOKS.get(slug, ())):
            path = folder / f'{name}.png'
            if path.is_file() and (image := _imread_unicode(path)) is not None:
                found.setdefault(slug, []).append(image)
    return found


def _bank(looks, sizes, *, inner=False):
    """每个角色的不同外观和尺寸一起比，最后只取一个最高分。"""
    return {slug: [cv2.resize(img[10:82, 10:82] if inner else img, (sz, sz), interpolation=cv2.INTER_AREA)
                   for img in images for sz in sizes]
            for slug, images in looks.items()}


def _round_scores(patch, bank, *, nokey=False):
    scores = {}
    for slug, faces in bank.items():
        best = -1.
        for face in faces:
            sz = face.shape[0]
            if min(patch.shape[:2]) < sz:
                continue
            mask = _circle_mask(sz, radius_ratio=0.42, mask_bottom_left_keycap=nokey)
            best = max(best, float(cv2.matchTemplate(patch, face, cv2.TM_CCOEFF_NORMED, mask=mask).max()))
        scores[slug] = best
    return scores


class CharacterRecognizer:
    """加载本地角色头像/元素/轮盘模板，提供多通道角色识别。"""

    def __init__(
        self,
        assets_dir: Path | str | None = None,
        wheel_cache_dir: Path | str | None = None,
    ):
        self.assets_dir = Path(assets_dir) if assets_dir is not None else DEFAULT_ASSETS_DIR
        self.wheel_cache_dir = Path(wheel_cache_dir) if wheel_cache_dir is not None else DEFAULT_WHEEL_CACHE_DIR
        self.reload()

    def reload(self) -> None:
        self._avatar_looks = _looks(self.assets_dir / 'avatars')
        self.avatars = {slug: faces[0] for slug, faces in self._avatar_looks.items()}
        self.elements = {}
        el_dir = self.assets_dir / 'elements'
        if el_dir.is_dir():
            for p in sorted(el_dir.glob('*.png')):
                if p.stem in ELEMENTS:
                    img = _imread_unicode(p)
                    if img is not None:
                        self.elements[p.stem] = img

        self._roster_bank = _bank(self._avatar_looks, (44, 52, 60, 72), inner=True)
        self._circle_bank = _bank(self._avatar_looks, (56, 64, 72))
        self._load_wheel()

    def _load_wheel(self):
        looks = _looks(self.assets_dir / 'wheel')
        for slug, cached in _looks(self.wheel_cache_dir).items():
            # 旧缓存里的侦探可能是任一外观，不能用它替换内置图。
            if slug in EXTRA_LOOKS:
                looks.setdefault(slug, []).extend(cached)
            else:
                looks[slug] = cached
        self.wheel_templates = {slug: faces[0] for slug, faces in looks.items()}
        self._wheel_bank = _bank(looks, (54, 60, 68))

    def detect_card_element(self, frame: np.ndarray, x0: int, y0: int) -> tuple[str | None, float]:
        """识别角色卡左上角的元素徽章。"""
        if not self.elements:
            return None, 0.0
        roi = frame[y0:y0 + 36, x0:x0 + 36]
        if roi.shape[0] < 24 or roi.shape[1] < 24:
            return None, 0.0
        best_elem, best_score = None, -1.0
        for elem, tpl in self.elements.items():
            for sz in (24, 28):
                t = tpl if tpl.shape[0] == sz else cv2.resize(tpl, (sz, sz), interpolation=cv2.INTER_AREA)
                v = float(cv2.matchTemplate(roi, t, cv2.TM_CCOEFF_NORMED).max())
                if v > best_score:
                    best_elem, best_score = elem, v
        return best_elem, max(0.0, best_score)

    def recognize_roster_grid(
        self,
        frame: np.ndarray,
        *,
        cols: tuple[int, ...] = ROSTER_COLS,
        rows: tuple[int, ...] = ROSTER_ROWS,
        cell_w: int = ROSTER_CELL_W,
        cell_h: int = ROSTER_CELL_H,
        task=None,
        read_levels: bool = False,
        min_score: float = 0.52,
        element_gate: float = 0.58,
    ) -> list[RosterCard]:
        """识别左侧角色选择网格中所有非空卡片，返回角色与点击坐标。"""
        img = _prepare_frame(frame)
        if not self.avatars:
            return []

        raw_cells: list[tuple[int, int, int, int, str | None, float, dict[str, float]]] = []
        for r_idx, y0 in enumerate(rows):
            for c_idx, x0 in enumerate(cols):
                patch = img[y0:y0 + cell_h, x0:x0 + cell_w]
                if patch.shape[:2] != (cell_h, cell_w):
                    continue
                # 空格子在深色底板上标准差与亮度极低
                if float(patch.std()) < 15.0 or float(patch.mean()) < 25.0:
                    continue
                elem, elem_sc = self.detect_card_element(img, x0, y0)
                if elem and elem_sc >= element_gate:
                    cands: Iterable[str] = [s for s in BY_ELEMENT.get(elem, ()) if s in self.avatars]
                else:
                    cands = self.avatars.keys()

                def score(slug):
                    return max(float(cv2.matchTemplate(patch, face, cv2.TM_CCOEFF_NORMED).max())
                               for face in self._roster_bank[slug])

                scores = {slug: score(slug) for slug in cands}
                # 元素徽章可能看错，分低时用全部角色复核。
                if scores and max(scores.values()) < 0.58 and len(scores) < len(self.avatars):
                    scores.update({slug: score(slug) for slug in self.avatars if slug not in scores})
                raw_cells.append((r_idx, c_idx, x0, y0, elem, elem_sc, scores))

        assigned = _unique_assign([item[6] for item in raw_cells], min_score=min_score)
        cards: list[RosterCard] = []
        for idx, (r_idx, c_idx, x0, y0, elem, elem_sc, _) in enumerate(raw_cells):
            if idx not in assigned:
                continue
            slug, sc, sec = assigned[idx]
            level = None
            if read_levels and task is not None and callable(getattr(task, 'ocr', None)):
                level = self._read_card_level(img, task, x0, y0 + cell_h, cell_w, ROSTER_LV_H)
            info = BY_SLUG[slug]
            cards.append(RosterCard(
                row=r_idx,
                col=c_idx,
                slug=slug,
                zh_name=info.zh_name,
                element=info.element,
                center=(x0 + cell_w // 2, y0 + cell_h // 2),
                box=(x0, y0, x0 + cell_w, y0 + cell_h),
                score=sc,
                second_score=sec,
                element_score=elem_sc,
                level=level,
            ))
        return cards

    @staticmethod
    def _read_card_level(frame: np.ndarray, task, x0: int, y0: int, w: int, h: int) -> int | None:
        from src.daily_flow.ocr import read_region_words
        text = ''.join(read_region_words(frame, task, x0, y0, x0 + w, y0 + h))
        m = _LEVEL_RE.search(text)
        return int(m.group(1)) if m else None

    def rank_cards(self, frame: np.ndarray, slug: str, corners: list[tuple[int, int]]) -> list[int]:
        """选人页的卡片按像不像 slug 从高到低排，返回 corners 的下标。只决定先点谁，不当作认出。"""
        bank = self._roster_bank.get(slug, ())

        def like(i: int) -> float:
            x, y = corners[i]
            card = frame[y:y + ROSTER_CELL_H, x:x + ROSTER_CELL_W, :3]
            return max((float(cv2.matchTemplate(card, face, cv2.TM_CCOEFF_NORMED).max()) for face in bank), default=0.)
        return sorted(range(len(corners)), key=like, reverse=True)

    @staticmethod
    def _is_empty_plus_slot(patch: np.ndarray) -> bool:
        """检测旅馆选人底部圆槽是否为空白 `+` 槽位（兼容 1 号位蓝紫发光环）。"""
        h, w = patch.shape[:2]
        cy, cx = h // 2, w // 2
        inner = patch[cy - 22:cy + 22, cx - 22:cx + 22]
        gray = cv2.cvtColor(inner, cv2.COLOR_BGR2GRAY)
        # 空白 `+` 槽特征：正中心十字局部最大亮线远亮于四个均匀暗象限
        cross_peak = min(float(gray[18:26, 12:32].max(axis=0).mean()),
                         float(gray[12:32, 18:26].max(axis=1).mean()))
        quads = np.concatenate([
            gray[4:16, 4:16].ravel(),
            gray[4:16, 28:40].ravel(),
            gray[28:40, 4:16].ravel(),
            gray[28:40, 28:40].ravel(),
        ])
        if cross_peak > 155.0 and float(quads.mean()) < 75.0 and float(quads.std()) < 38.0:
            return True
        hsv = cv2.cvtColor(inner, cv2.COLOR_BGR2HSV)
        return float(hsv[:, :, 1].mean()) < 42.0 and float((gray < 75).mean()) > 0.62

    def recognize_hotel_slots(
        self,
        frame: np.ndarray,
        *,
        centers: tuple[tuple[int, int], ...] = HOTEL_SLOT_CENTERS,
        min_score: float = 0.58,
    ) -> list[SlotState]:
        """识别旅馆「选择角色」页面底部 4 个圆槽（主控 + 3 协战）的占用与角色身份。"""
        img = _prepare_frame(frame)
        occupied_indices: list[int] = []
        cand_scores: list[dict[str, float]] = []
        slot_flags: list[bool] = []

        for idx, (cx, cy) in enumerate(centers):
            hw = 46
            patch = img[cy - hw:cy + hw, cx - hw:cx + hw]
            if self._is_empty_plus_slot(patch):
                slot_flags.append(False)
                continue
            slot_flags.append(True)
            occupied_indices.append(idx)
            cand_scores.append(_round_scores(patch, self._circle_bank))

        assigned = _unique_assign(cand_scores, min_score=min_score)
        occ_map = {slot_idx: assigned.get(pos) for pos, slot_idx in enumerate(occupied_indices)}
        results: list[SlotState] = []
        for idx, (cx, cy) in enumerate(centers):
            if not slot_flags[idx]:
                results.append(SlotState(idx, (cx, cy), False, None, None, 0.0, 0.0))
            else:
                match = occ_map.get(idx)
                if match is None:
                    results.append(SlotState(idx, (cx, cy), True, None, None, 0.0, 0.0))
                else:
                    slug, sc, sec = match
                    results.append(SlotState(idx, (cx, cy), True, slug, zh_name(slug), sc, sc - sec))
        return results

    def recognize_heads(
        self,
        frame: np.ndarray,
        centers: tuple[tuple[int, int], ...],
        source: str,
        *,
        min_score: float = 0.85,
        min_margin: float = 0.10,
    ) -> TeamState | None:
        """认出排成一排的圆形头像，第一个是主控。「+」是空位；认不准的留空，complete 为 False。

        只比脸正中的一块方形，圆框、外圈光效和背景都不参与。
        """
        img = _prepare_frame(frame)
        patches = [img[cy - 46:cy + 46, cx - 46:cx + 46] for cx, cy in centers]
        filled = [i for i, patch in enumerate(patches) if not self._is_empty_plus_slot(patch)]
        scores = [dict.fromkeys(self.avatars, -1.0) for _ in filled]
        for size in range(48, 81, 4):
            cut = slice(size // 2 - round(size * .27), size // 2 + round(size * .27))
            for slug, heads in self._avatar_looks.items():
                for head in heads:
                    face = cv2.resize(head, (size, size), interpolation=cv2.INTER_AREA)[cut, cut]
                    for found, idx in zip(scores, filled):
                        v = float(cv2.matchTemplate(patches[idx][10:82, 10:82], face, cv2.TM_CCOEFF_NORMED).max())
                        found[slug] = max(found[slug], v)
        sure = {filled[pos]: match for pos, match in _unique_assign(scores, min_score=min_score).items()
                if match[1] - match[2] >= min_margin}
        if not sure:
            return None
        members = tuple(sure[i][0] if i in sure else None for i in range(len(centers)))
        return TeamState(
            active=members[0],
            members=members,
            source=source,
            confidence=min(score for _, score, _ in sure.values()),
            complete=len(sure) == len(filled),
        )

    def recognize_wheel(
        self,
        frame: np.ndarray,
        *,
        min_score: float = 0.75,
        min_margin: float = 0.08,
    ) -> TeamState | None:
        """识别左下角 4 人常驻轮盘（12 点位为主控，2/3/4 号位带去角标圆形掩膜）。"""
        img = _prepare_frame(frame)
        if not self.wheel_templates:
            return None
        cand_scores: list[dict[str, float]] = []
        for _, cx, cy, half, nokey in WHEEL_SLOTS:
            hw = half + 8
            patch = img[max(0, cy - hw):min(1080, cy + hw), max(0, cx - hw):min(1920, cx + hw)]
            black_rows = (patch.max(axis=(1, 2)) == 0)
            if black_rows.any() and int(np.argmax(black_rows)) < 48:
                cand_scores.append({})
                continue
            cand_scores.append(_round_scores(patch, self._wheel_bank, nokey=nokey))

        assigned = _unique_assign(cand_scores, min_score=min_score)
        members: list[str | None] = []
        confs: list[float] = []
        for idx in range(len(WHEEL_SLOTS)):
            match = assigned.get(idx)
            if match and (match[1] - match[2] >= min_margin or len(self.wheel_templates) == 1):
                members.append(match[0])
                confs.append(match[1])
            else:
                members.append(None)
        if not any(members):
            return None
        return TeamState(
            active=members[0],
            members=tuple(members),
            source='wheel',
            confidence=min(confs) if confs else 0.0,
            complete=all(members),
        )

    def learn_wheel_from_frame(self, frame: np.ndarray, members: tuple[str | None, ...]) -> list[str]:
        """在已知当前 4 人编队顺序时，将左下角轮盘裁图缓存为后续轮盘识别模板。"""
        img = _prepare_frame(frame)
        saved: list[str] = []
        for i, ((_, cx, cy, half, _), slug) in enumerate(zip(WHEEL_SLOTS, members)):
            if not slug or slug not in BY_SLUG:
                continue
            patch = img[cy - half:cy + half, cx - half:cx + half]
            if patch.shape[0] != half * 2 or patch.shape[1] != half * 2:
                continue
            if (patch.max(axis=2) == 0).mean() > 0.15:
                continue
            tpl = cv2.resize(patch, (60, 60), interpolation=cv2.INTER_AREA)
            name = slug
            if slug in EXTRA_LOOKS and slug in self.wheel_templates:
                # 队伍里两位侦探都叫侦探。认得的不用再存，另一种外观单独存。
                seen = self.recognize_wheel(img)
                if seen and seen.members[i]:
                    continue
                name = EXTRA_LOOKS[slug][0]
            if _imwrite_unicode(self.wheel_cache_dir / f'{name}.png', tpl):
                saved.append(slug)
        if saved:
            self._load_wheel()
        return saved

    @staticmethod
    def read_selected_preview(frame: np.ndarray, task) -> dict:
        """读取选人页中央角色预览区的中文名与旅馆流派标签（作为高置信度 OCR 核验）。"""
        from src.daily_flow.ocr import read_region_words
        img = _prepare_frame(frame)
        name_text = ''.join(read_region_words(img, task, 1120, 540, 1460, 610))
        tag_words = read_region_words(img, task, 1065, 615, 1340, 675)
        info = resolve_character(name_text)
        return {
            'raw_name': name_text,
            'slug': info.slug if info else None,
            'zh_name': info.zh_name if info else None,
            'tags': tuple(w for w in tag_words if w and not w.lower().startswith('level')),
        }


def select_lineup(
    cards: Iterable[RosterCard],
    *,
    desired: Iterable[str] = (),
    preferred_element: str | None = None,
    preferred_tags: Iterable[str] = (),
    size: int = 4,
) -> list[RosterCard]:
    """根据策略从已识别卡片列表中选出按 1~4 号位排好序的目标阵容。

    - 若指定了 `desired`（中英文名或 slug 列表），严格按顺序优先放入对应槽位；
    - 剩余空位按「1号主控优先 striker/高星/高等级/匹配元素与流派，2~4号补 breaker/support/healer」自动补齐。
    """
    by_slug = {c.slug: c for c in cards}
    picked: list[RosterCard] = []
    used: set[str] = set()

    for raw in desired:
        info = resolve_character(raw)
        if info and info.slug in by_slug and info.slug not in used:
            picked.append(by_slug[info.slug])
            used.add(info.slug)
            if len(picked) >= size:
                return picked

    pref_tags = set(preferred_tags)
    remaining = [c for c in cards if c.slug not in used]

    while len(picked) < size and remaining:
        is_lead = (len(picked) == 0)
        lead_elem = BY_SLUG[picked[0].slug].element if picked else preferred_element
        picked_roles = {BY_SLUG[c.slug].role for c in picked}

        def score_card(card: RosterCard) -> tuple:
            info = BY_SLUG[card.slug]
            pts = 0.0
            if is_lead:
                if info.role == 'striker':
                    pts += 50.0
                elif info.role == 'breaker':
                    pts += 20.0
            else:
                if info.role == 'healer' and 'healer' not in picked_roles:
                    pts += 35.0
                elif info.role == 'breaker' and 'breaker' not in picked_roles:
                    pts += 32.0
                elif info.role == 'support':
                    pts += 28.0
                elif info.role == 'striker':
                    pts += 10.0
            if preferred_element and info.element == preferred_element:
                pts += 25.0
            elif not is_lead and lead_elem and info.element == lead_elem:
                pts += 12.0
            if pref_tags:
                pts += 10.0 * len(pref_tags.intersection(info.hotel_card_tags(is_lead)))
            pts += 8.0 if info.rarity >= 5 else 0.0
            if card.level is not None:
                pts += card.level * 0.6
            # 列表靠前的卡在游戏内默认按等级降序排列，轻微加分作为平手打破
            rank_bias = -(card.row * 4 + card.col) * 0.5
            return (pts + rank_bias, card.score)

        best = max(remaining, key=score_card)
        picked.append(best)
        used.add(best.slug)
        remaining.remove(best)

    return picked
