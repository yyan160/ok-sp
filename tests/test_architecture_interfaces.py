from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from src.daily_flow import template_match
from src.daily_flow.modules import reward_ui, training_reward_vision
from src.estate_run import BONUS, ESC

# 地产输入层在导入时就需要 pywin32、psutil 和 OK 运行库，只在 Windows 上导入；
# Windows 上导入失败照常报错，其他系统只跳过下面依赖它的用例。
if sys.platform == 'win32':
    from src.estate_input import EstateInput
    from src.estate_live import LiveInput


class ArchitectureInterfacesTest(unittest.TestCase):
    def test_common_template_contract_and_offline_marker(self):
        self.assertIs(reward_ui.Feature, template_match.Feature)
        self.assertIs(reward_ui.unique_hit, template_match.unique_hit)
        def scene(side):
            def hit(name, x, y, r, b, threshold):
                if name.startswith('hud_'):
                    return (x, y)
                if name not in ('training_mark', 'training_reward_side'):
                    return None
                if side == 'left' and x == 155 and r == 372:
                    return (355, 400)
                if side == 'right' and x == 1548 and r == 1765:
                    return (1565, 400)
                return None
            return training_reward_vision.observe_reward_marker(None, hit).page
        self.assertEqual(scene('left'), 'reward_left_edge')
        self.assertEqual(scene('right'), 'reward_right_edge')
        self.assertEqual(scene('none'), 'reward_world')

    @unittest.skipUnless(sys.platform == 'win32',
                         '需要 Windows：src.estate_input 导入时依赖 win32gui、psutil 和 OK 运行库')
    def test_estate_only_driver_keeps_lock_before_click(self):
        self.assertFalse(hasattr(LiveInput, 'send'))
        self.assertFalse(hasattr(LiveInput, 'confirmed'))
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / 'pending.txt'
            driver = Mock(spec=EstateInput)
            driver.journal = None
            driver.point = None
            driver.pending = None
            driver.size = (1920, 1080)
            driver.target = 1
            driver.capture = Mock()
            driver.capture.get_abs_cords.return_value = (110, 400)
            btn = SimpleNamespace(name=BONUS, center=lambda: (110, 400))
            driver.click.side_effect = lambda **kw: self.assertTrue(lock.exists())
            with patch('src.estate_input.LOCK', lock), \
                 patch('src.estate_input.win32gui.ClientToScreen', return_value=(110, 400)), \
                 patch('src.estate_input.win32gui.WindowFromPoint', return_value=1):
                EstateInput.send(driver, ESC, ())
                driver.send_key.assert_called_once_with('esc', down_time=.06)
                self.assertFalse(lock.exists())
                EstateInput.send(driver, BONUS, (btn,))
                driver.click.assert_called_once_with(name=BONUS, down_time=.06)
                self.assertEqual(driver.pending, BONUS)
                EstateInput.confirmed(driver, BONUS)
                self.assertFalse(lock.exists())
