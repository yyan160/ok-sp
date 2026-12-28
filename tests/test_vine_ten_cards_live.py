"""#193 用合成牌桌核对十张手牌的默认点选和离线对照结果。"""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

import cv2

from src.daily_flow import activities
from src.daily_flow.modules import vine_recog as recog
from tests.test_vine_discard import FEATURES, step, table
from tests.test_vine_duplicate import play
from tests.test_vine_raised import bright
from tests.test_vine_ten_cards import EIGHT, ELEVEN, NINE, TEN, click_slot
from tools import offline_replay as replay


class LiveScopeTests(unittest.TestCase):
    def test_full_hands_use_their_own_layout(self):
        for cards, size in ((EIGHT, ''), (NINE, '9/9'), (TEN, '10/10'), (ELEVEN, '11/11')):
            self.assertEqual(step(table(cards), play(4), size=size)[0]['click'], (recog.card_center_x(len(cards), 4), 965))

    def test_clicks_stay_on_each_visible_card_at_measured_drift(self):
        # 尔阁 10/10 的牌角横偏 -7～+1，纵偏 -1～0。按两端核对，右邻牌左边就是本张可见部分的右边。
        for i in range(10):
            for raised, choice, top, y in (((), play(i), 809, 965), ((i,), play((i+1) % 10), 742, 780)):
                state, _ = step(table(TEN, raised), choice, size='10/10')
                x = recog.card_center_x(10, i)
                self.assertEqual(state.get('click'), (x, y))
                self.assertTrue(activities.point_allowed('vine', 'hand', (x, y)))
                for dx in (-7, 1):
                    xs = [round(534 + 88.1*j) + dx for j in range(10)]
                    self.assertEqual(click_slot(xs, x)[0], i)
                for dy in (-1, 0):
                    self.assertTrue(top+dy <= y < top+dy+165)


class OfflineTests(unittest.TestCase):
    def test_only_bright_top_needs_the_offline_rule(self):
        with tempfile.TemporaryDirectory() as folder:
            frame = table(TEN, (3,))
            cv2.imwrite(str(Path(folder, '0.png')), frame)
            cv2.imwrite(str(Path(folder, '1.png')), bright(frame, 3, 729, count=10))
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(replay.main(['vine-table', folder, '--hand-size', '10'], features=FEATURES), 0)
        row, glare = json.loads(out.getvalue())['images']
        self.assertEqual(row['改后']['判定'], '牌桌已确认')
        self.assertEqual({s['改后'] for s in row['牌位']}, {'已读出'})
        self.assertEqual(glare['改后']['判定'], '牌桌已确认（仅离线，实机未启用）')
        self.assertEqual(glare['牌位'][3]['改后'], '已读出（仅离线，实机未启用）')
        self.assertEqual([s['槽'] for s in row['牌位'] if s['抬起']], [4])
        self.assertEqual((len(row['牌角位置']), row['提示']), (10, []))


if __name__ == '__main__':
    unittest.main()
