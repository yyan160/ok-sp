"""红藤换卡安全护栏与同店续局 base_hand 回归测试。"""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow.journal import ActionJournal
from src.daily_flow.modules import vine_plan, vine_resume, vine_sale, vine_shop, vine_shop_goods as goods
from src.daily_flow.modules.vine_shop_goods import Offer


class _Frame(str):
    def __getitem__(self, item):
        return self if isinstance(item, tuple) else super().__getitem__(item)


class VineSaleSafetyTest(unittest.TestCase):
    def test_full_inventory_hand_limit_requires_confirmed_hand_count_eight(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        frame[290:470, 449:463, :3] = 180
        task = NS(vine_hand_count=None)

        def fake_read(fr, t, x1, y1, x2, y2):
            if (x1, y1, x2, y2) == (821, 460, 937, 496):
                return ('7', '购买')
            if (x1, y1, x2, y2) == (589, 285, 945, 430):
                return ('特权', '手牌上限+1')
            if (x1, y1, x2, y2) == (246, 208, 405, 255):
                return ('知情者5/5',)
            return ()

        with patch.object(goods, 'shop_ready', return_value=True), \
                patch.object(goods, 'buy_button', side_effect=lambda f, h, x, y: (894, 475) if (x, y) == (0, 0) else None), \
                patch.object(goods, '_read', side_effect=fake_read):
            for hc, expected in ((None, 0), (9, 0), (8, 1)):
                task.vine_hand_count = hc
                got = goods.read_offers(frame, task, lambda *a, **k: None, 25, include_full=True)
                with self.subTest(hand_count=hc):
                    self.assertEqual(len(got), expected)

        priv = Offer('特权', (0, 0), 25, (0, 0), (894, 475), price=7, category='white',
                     name='特权', owned=5, effect='hand_limit', description='手牌上限+1', capacity=5)
        held = [dict(name='长风之冠', paid=6, fated=False, description='羽毛花色传闻计分时+3可信度')] + [
            dict(name=f'牌{i}', paid=6, fated=True, description=f'其他说明文本内容{i}') for i in range(4)
        ]
        pos = NS(center=lambda: (320, 229), name='知情者5/5')
        for hc in (None, 9):
            ops = []
            t = NS(config={'使用秘密线索升级牌型': True, vine_sale.SALE_OPTION: True,
                           vine_plan.POLICY_OPTION: vine_plan.ES_POLICY},
                   vine_hand_count=hc, ocr=lambda *a, **k: [pos], sleep=lambda _: None)
            j = NS(assert_clear=Mock(), begin=Mock(return_value='tok'), confirm=Mock(), mark_uncertain=Mock())
            native = NS(point=None, click_client=lambda label, pt, g: ops.append(label))
            res = vine_sale.execute_sale(
                t, native, NS(assert_valid=lambda: None), j,
                lambda: (_Frame('shop'), None), lambda: None,
                offer=priv, index=0, held=held, all_offers=lambda *a, **k: [priv],
                shop=lambda f, h: True, clues=lambda f, t_: 25, refund=3,
                plan_policy=vine_plan.ES_POLICY,
            )
            with self.subTest(execute_sale_hc=hc):
                self.assertIsNone(res)
                self.assertEqual(ops, [])
                j.begin.assert_not_called()

    def test_cross_policy_sale_dispatch_is_blocked_at_entry_and_handle_shop(self):
        held = [
            dict(id='named', name='白银生长', paid=6, fated=False, description='回合结束时获得4则秘密线索。'),
            dict(id='named', name='长风之冠', paid=6, fated=True, description='羽毛花色传闻计分时+3可信度'),
            dict(id='named', name='霜雪之冠', paid=6, fated=True, description='雪花花色传闻计分时+3可信度'),
            dict(id='named', name='金月之冠', paid=6, fated=True, description='月牙花色传闻计分时+3可信度'),
            dict(id='named', name='节俭', paid=6, fated=True, description='每有1次剩余弃牌次数+25传闻'),
        ]
        wanted = Offer('加冕', (0, 0), 25, (0, 0), (894, 475), price=6, category='white',
                       name='加冕', owned=5, description='K和Q计分时可信度x2', capacity=5)
        pos = NS(center=lambda: (320, 229), name='知情者5/5')
        s = vine_plan.Strategy()
        s.policy = vine_plan.HIGHSCORE_POLICY
        s.role = 1
        s.round = '10/14'
        s.round_shape = (8, 4, 3)
        s.knowers = deepcopy(held)
        s.last_sale_policy = vine_plan.HIGHSCORE_POLICY

        ops = []
        task = NS(config={vine_shop.OPTION: True, vine_sale.SALE_OPTION: True,
                          vine_plan.POLICY_OPTION: vine_plan.ES_POLICY},
                  vine_hand_count=8, ocr=lambda *a, **k: [pos], sleep=lambda _: None,
                  info_set=lambda *a: None)
        j = NS(assert_clear=Mock(), begin=Mock(return_value='tok'), confirm=Mock(), mark_uncertain=Mock())
        native = NS(point=None, click_client=lambda label, pt, g: ops.append(label))
        res = vine_sale.execute_sale(
            task, native, NS(assert_valid=lambda: None), j,
            lambda: (_Frame('shop'), None), lambda: None,
            offer=wanted, index=0, held=s.knowers, all_offers=lambda *a, **k: [wanted],
            shop=lambda f, h: True, clues=lambda f, t_: 25, refund=3,
            strategy=s, plan_policy=vine_plan.HIGHSCORE_POLICY,
        )
        self.assertIsNone(res)
        self.assertEqual(ops, [])
        j.begin.assert_not_called()

        s.sell_pair = lambda opts: (setattr(s, 'last_sale_policy', vine_plan.HIGHSCORE_POLICY) or (wanted, 0, 3))
        with patch.object(vine_shop, '_offer', return_value=None), \
                patch.object(vine_shop, '_all_offers', return_value=(wanted,)), \
                patch.object(vine_shop, '_shop', return_value=True):
            vine_shop.handle_shop(
                task, native, NS(assert_valid=lambda: None), j,
                lambda: (_Frame('shop'), None), lambda: None, strategy=s,
            )
        self.assertEqual(ops, [])
        self.assertFalse(s.sold)

    def test_post_journal_begin_recheck_withdraws_unsent_or_marks_uncertain(self):
        held = [
            dict(id='named', name='白银生长', paid=6, fated=False, description='回合结束时获得4则秘密线索。'),
            dict(id='named', name='长风之冠', paid=6, fated=True, description='羽毛花色传闻计分时+3可信度'),
            dict(id='named', name='霜雪之冠', paid=6, fated=True, description='雪花花色传闻计分时+3可信度'),
            dict(id='named', name='金月之冠', paid=6, fated=True, description='月牙花色传闻计分时+3可信度'),
            dict(id='named', name='节俭', paid=6, fated=True, description='每有1次剩余弃牌次数+25传闻'),
        ]
        pos = NS(center=lambda: (320, 229), name='知情者5/5')
        wanted_crown = Offer('加冕', (0, 0), 25, (0, 0), (894, 475), price=6, category='white',
                             name='加冕', owned=5, description='K和Q计分时可信度x2', capacity=5)
        wanted_priv = Offer('特权', (0, 0), 25, (0, 0), (894, 475), price=7, category='white',
                            name='特权', owned=5, effect='hand_limit', description='手牌上限+1', capacity=5)

        for mode, offer_obj in (('policy_flip', wanted_crown), ('sale_off', wanted_crown), ('hand_9', wanted_priv)):
            with TemporaryDirectory() as tmp:
                j = ActionJournal(Path(tmp) / 'pending.json').vine_shop()
                real_begin = j.begin
                task = NS(config={'使用秘密线索升级牌型': True, vine_sale.SALE_OPTION: True,
                                  vine_plan.POLICY_OPTION: vine_plan.ES_POLICY},
                          vine_hand_count=8, ocr=lambda *a, **k: [pos], sleep=lambda _: None)

                def begin_race(plan, _mode=mode, _real=real_begin, _task=task):
                    tok = _real(plan)
                    if _mode == 'policy_flip':
                        _task.config[vine_plan.POLICY_OPTION] = vine_plan.HIGHSCORE_POLICY
                    elif _mode == 'sale_off':
                        _task.config[vine_sale.SALE_OPTION] = False
                    elif _mode == 'hand_9':
                        _task.vine_hand_count = 9
                    return tok

                j.begin = begin_race
                s = vine_plan.Strategy()
                s.policy = vine_plan.ES_POLICY
                s.last_sale_policy = vine_plan.ES_POLICY
                ops, stage = [], ['shop']
                native = NS(point=None)

                def click(label, pt, guard, _native=native, _ops=ops, _stage=stage):
                    _native.point = None
                    guard()
                    _native.point = pt
                    try:
                        guard()
                        _ops.append(label)
                        if label == 'vine_inspect_knower':
                            _stage[0] = 'popup'
                    finally:
                        _native.point = None

                native.click_client = click
                with patch.object(vine_sale, 'stock', return_value=(5, 5)), \
                        patch.object(vine_sale, 'read_sale', return_value=vine_sale.Sale((511, 280), 3)):
                    with self.assertRaisesRegex(RuntimeError, '自动卖卡已关闭'):
                        vine_sale.execute_sale(
                            task, native, NS(assert_valid=lambda: None), j,
                            lambda: (_Frame(stage[0]), None), lambda: None,
                            offer=offer_obj, index=0, held=held, all_offers=lambda *a, **k: [offer_obj],
                            shop=lambda f, h: True, clues=lambda f, t_: 25, refund=3,
                            strategy=s, plan_policy=vine_plan.ES_POLICY,
                        )
                with self.subTest(mode=mode):
                    self.assertEqual(ops, ['vine_inspect_knower'])
                    self.assertFalse(j.has_pending())

        with TemporaryDirectory() as tmp:
            j = ActionJournal(Path(tmp) / 'pending.json').vine_shop()
            real_begin = j.begin
            captured = []
            task = NS(config={'使用秘密线索升级牌型': True, vine_sale.SALE_OPTION: True,
                              vine_plan.POLICY_OPTION: vine_plan.ES_POLICY},
                      vine_hand_count=8, ocr=lambda *a, **k: [pos], sleep=lambda _: None)

            def begin_keep(plan):
                tok = real_begin(plan)
                captured.append(tok)
                task.config[vine_plan.POLICY_OPTION] = vine_plan.HIGHSCORE_POLICY
                return tok

            j.begin = begin_keep
            j.withdraw_unsent = lambda tok: False
            with patch.object(j, 'mark_uncertain', wraps=j.mark_uncertain) as spy_uncertain:
                s = vine_plan.Strategy()
                s.policy = vine_plan.ES_POLICY
                s.last_sale_policy = vine_plan.ES_POLICY
                ops, stage = [], ['shop']
                native = NS(point=None)

                def click_keep(label, pt, guard):
                    native.point = None
                    guard()
                    native.point = pt
                    try:
                        guard()
                        ops.append(label)
                        if label == 'vine_inspect_knower':
                            stage[0] = 'popup'
                    finally:
                        native.point = None

                native.click_client = click_keep
                with patch.object(vine_sale, 'stock', return_value=(5, 5)), \
                        patch.object(vine_sale, 'read_sale', return_value=vine_sale.Sale((511, 280), 3)):
                    with self.assertRaisesRegex(RuntimeError, '自动卖卡已关闭'):
                        vine_sale.execute_sale(
                            task, native, NS(assert_valid=lambda: None), j,
                            lambda: (_Frame(stage[0]), None), lambda: None,
                            offer=wanted_crown, index=0, held=held, all_offers=lambda *a, **k: [wanted_crown],
                            shop=lambda f, h: True, clues=lambda f, t_: 25, refund=3,
                            strategy=s, plan_policy=vine_plan.ES_POLICY,
                        )
                self.assertEqual(ops, ['vine_inspect_knower'])
                spy_uncertain.assert_called_once()
                self.assertEqual(spy_uncertain.call_args.args[0], captured[0])
                saved = json.loads(j.path.read_text(encoding='utf8'))
                self.assertEqual(saved['token'], captured[0])
                self.assertTrue(saved['uncertain'])

    def test_privilege_same_shop_resume_persists_base_hand_and_legacy_blocks_sale(self):
        priv = Offer('特权', (0, 0), 25, (0, 0), (894, 475), price=7, category='white',
                     name='特权', owned=4, effect='hand_limit', description='手牌上限+1', capacity=5)
        crown = Offer('加冕', (0, 0), 18, (540, 0), (1434, 475), price=6, category='white',
                      name='加冕', owned=5, description='K和Q计分时可信度x2', capacity=5)
        s = vine_plan.Strategy()
        s.policy = vine_plan.ES_POLICY
        s.role = 1
        s.round = '13/14'
        s.target = 25000
        s.money = 25
        s.round_shape = (8, 4, 3)
        s.stock = (4, 5)
        s.knowers = [
            dict(id='named', name='白银生长', paid=6, fated=False, description='回合结束时获得4则秘密线索。'),
            dict(id='named', name='长风之冠', paid=6, fated=True, description='羽毛花色传闻计分时+3可信度'),
            dict(id='named', name='霜雪之冠', paid=6, fated=True, description='雪花花色传闻计分时+3可信度'),
            dict(id='named', name='金月之冠', paid=6, fated=True, description='月牙花色传闻计分时+3可信度'),
        ]
        s.bought(priv)
        self.assertEqual(s.base_hand_obs, 8)

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'vine-resume.json'
            rec = vine_resume.Record(path)
            rec.page = 'shop'
            rec.round = '13/14'
            rec.plays, rec.discards = 4, 3
            rec.save(s)
            self.assertEqual(json.loads(path.read_text(encoding='utf8'))['base_hand'], 8)

            # Confirmed resume restores base_hand=8 and keeps normal swap behavior
            s_ok = vine_plan.Strategy()
            s_ok.policy = vine_plan.ES_POLICY
            s_ok.stock = (5, 5)
            s_ok.money = 18
            rec_ok = vine_resume.Record(path)
            rec_ok.page = 'shop'
            rec_ok.round = '13/14'
            rec_ok._restore(s_ok, NS(info_set=lambda *a: None))
            self.assertEqual(s_ok.base_hand_obs, 8)
            self.assertFalse(s_ok.base_hand_uncertain)
            self.assertIsNotNone(s_ok.sell_pair([crown]))

            # Legacy save missing 'base_hand' while holding 特权 blocks auto-sale across ES & HIGHSCORE
            raw = json.loads(path.read_text(encoding='utf8'))
            raw.pop('digest', None)
            raw.pop('base_hand', None)
            raw['digest'] = vine_resume._digest(raw)
            legacy_path = Path(tmp) / 'vine-resume-legacy.json'
            legacy_path.write_text(json.dumps(raw, ensure_ascii=False), encoding='utf8')

            for pol in (vine_plan.ES_POLICY, vine_plan.HIGHSCORE_POLICY):
                with self.subTest(policy=pol):
                    s_leg = vine_plan.Strategy()
                    s_leg.policy = pol
                    s_leg.stock = (5, 5)
                    s_leg.money = 18
                    rec_leg = vine_resume.Record(legacy_path)
                    rec_leg.page = 'shop'
                    rec_leg.round = '13/14'
                    rec_leg._restore(s_leg, NS(info_set=lambda *a: None))
                    self.assertIsNone(s_leg.base_hand_obs)
                    self.assertTrue(s_leg.base_hand_uncertain)
                    self.assertIsNone(s_leg.sell_pair([crown]))
                    # Live 9-card hand restores certainty
                    s_leg.decide('aY kY qY jY tR 9B 8G 5R 2B'.split(), 3, 4, 150, {})
                    self.assertEqual(s_leg.base_hand_obs, 8)
                    self.assertFalse(s_leg.base_hand_uncertain)
                    self.assertIsNotNone(s_leg.sell_pair([crown]))


if __name__ == '__main__':
    unittest.main()
