"""左栏状态测试，不把首通提示或固定难度编号当成通关回执。"""
import unittest

import cv2
import numpy as np

from src.daily_flow.modules.vine_progress import ROWS, next_stage_ready, next_stage_selection, stage_evidence
from src.resolution import normalize_frame

SIZES = ((3840, 2160), (2560, 1440), (1920, 1080), (1600, 900), (1280, 720))


def thin_page(size, selected, *, cleared=None, locked=None):
    """线宽和颜色照 4K 实际画面画的左栏：先画 4 倍大，缩到客户区尺寸，再像实际运行那样统一到 1080p。

    锁和圆圈只有 1.3 像素宽，选中框上沿是微光加一条细线；未选中的行也有自己的上沿细线。"""
    column = np.full((4320, 1000, 3), 12, np.uint8)
    cleared = range(selected) if cleared is None else cleared
    locked = range(selected+1, len(ROWS)) if locked is None else locked
    gray = (129, 129, 129)
    for i, y in enumerate(4*row for row in ROWS):
        ring = 410, y+6
        if i not in locked:
            column[y-164:y+148, 280:] = 33
            cv2.circle(column, ring, 61, (62, 62, 62), 3)
        if i in cleared:
            cv2.polylines(column, [np.array([(368, y), (400, y+32), (452, y-36)])], False, (60, 190, 140), 24)
        if i in locked:
            cv2.circle(column, ring, 61, (4, 3, 3), -1)
            cv2.circle(column, ring, 61, (135, 160, 169), 3)
            cv2.rectangle(column, (384, y-3), (436, y+32), gray, 3)
            cv2.ellipse(column, (410, y-4), (15, 19), 0, 180, 360, gray, 3)
            cv2.circle(column, (410, y+18), 5, gray, -1)
        if i == selected or i == selected-1:
            column[y-184:y-164, 320:920] = np.linspace((47, 59, 62), (99, 141, 152), 20)[:, None]
            column[y-164:y-162, 320:920] = (0, 174, 255)
            column[y-162:y-160, 320:920] = (31, 95, 142)
        if i == selected:
            column[y+158:y+173, 288:992] = (138, 204, 217)
    w, h = size
    frame = np.zeros((h, w, 3), np.uint8)
    small = cv2.resize(column, (round(250*w/1920), h), interpolation=cv2.INTER_AREA)
    frame[:, :small.shape[1]] = small
    return normalize_frame(frame)


class VineProgressTests(unittest.TestCase):
    def image(self, selected, *, completed=None, locked=None):
        frame = np.zeros((1080,1920,3), np.uint8)
        completed = range(selected) if completed is None else completed
        locked = range(selected+1,len(ROWS)) if locked is None else locked
        for i in completed:
            y = ROWS[i]
            frame[y-10:y+10,90:110] = (60,190,140)
        for i in locked:
            y = ROWS[i]
            frame[y-7:y+7,95:109] = (165,180,185)
        y = ROWS[selected]
        frame[y-43:y-40,70:250] = (95,180,205)
        frame[y+37:y+41,70:250] = (95,180,205)
        return frame

    def test_previous_completed_selection_can_click_only_verified_next_row(self):
        frame=self.image(1)
        y=ROWS[1]
        frame[y-45:y-35,70:250]=0
        frame[y+35:y+45,70:250]=0
        y=ROWS[0]
        frame[y-43:y-40,70:250]=(95,180,205)
        frame[y+37:y+41,70:250]=(95,180,205)
        self.assertFalse(next_stage_ready(frame))
        self.assertEqual(next_stage_selection(frame),(180,ROWS[1]))
        self.assertIn('选中=(1,)',stage_evidence(frame))
        frame[ROWS[1]-7:ROWS[1]+7,95:109]=(165,180,185)
        self.assertIsNone(next_stage_selection(frame))

    def test_every_supported_next_row_including_last(self):
        for selected in range(1,8):
            with self.subTest(selected=selected):
                self.assertTrue(next_stage_ready(self.image(selected)))

    def test_does_not_replay_completed_or_enter_locked_selection(self):
        self.assertFalse(next_stage_ready(self.image(2, completed=(0,1,2))))
        self.assertFalse(next_stage_ready(self.image(2, locked=range(2,8))))
        self.assertFalse(next_stage_ready(self.image(0)))

    def test_missing_prior_check_unlocked_lower_row_and_multiple_highlights_stop(self):
        self.assertFalse(next_stage_ready(self.image(5, completed=(0,1,3,4))))
        self.assertFalse(next_stage_ready(self.image(2, locked=(4,5,6,7))))
        frame = self.image(2)
        y = ROWS[3]
        frame[y-43:y-40,70:250] = (95,180,205)
        frame[y+37:y+41,70:250] = (95,180,205)
        self.assertFalse(next_stage_ready(frame))

    def test_missing_border_or_wrong_frame_rejected_and_input_unmodified(self):
        frame = self.image(5)
        original = frame.copy()
        self.assertTrue(next_stage_ready(frame))
        np.testing.assert_array_equal(frame, original)
        frame[ROWS[5]+35:ROWS[5]+45,70:250] = 0
        self.assertFalse(next_stage_ready(frame))
        for bad in (None, np.zeros((720,1280,3),np.uint8), original[:,:,0], original.astype(float)):
            self.assertFalse(next_stage_ready(bad))

    def test_thin_lines_read_the_same_at_every_window_size(self):
        for size in SIZES:
            for selected in (1, 3, 7):
                with self.subTest(size=size, selected=selected):
                    frame = thin_page(size, selected)
                    states = ('已通关',)*selected + ('无勾锁',) + ('锁定',)*(7-selected)
                    self.assertEqual(stage_evidence(frame), f'选中={(selected+1,)}，关卡状态={states}')
                    self.assertTrue(next_stage_ready(frame))

    def test_thin_lines_still_stop_on_wrong_states_at_every_window_size(self):
        for size in SIZES:
            with self.subTest(size=size):
                done = thin_page(size, 2, cleared=(0, 1, 2), locked=range(4, 8))
                self.assertFalse(next_stage_ready(done))
                self.assertEqual(next_stage_selection(done), (180, ROWS[3]))
                self.assertFalse(next_stage_ready(thin_page(size, 2, locked=range(2, 8))))
                self.assertFalse(next_stage_ready(thin_page(size, 2, locked=(4, 5, 6, 7))))
                self.assertFalse(next_stage_ready(thin_page(size, 5, cleared=(0, 1, 3, 4))))
