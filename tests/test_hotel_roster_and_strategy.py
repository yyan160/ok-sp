"""旅馆选人排位（hotel_roster）与角色驱动三选一策略（hotel_catalog / hotel_strategy）离线单测。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src.daily_flow.char_catalog import BY_SLUG, CharacterInfo, resolve_character
from src.daily_flow.char_recog import (
    HOTEL_CLEAR_BUTTON,
    HOTEL_REGISTER_BUTTON,
    HOTEL_SLOT_CENTERS,
    ROSTER_COLS,
    ROSTER_ROWS,
    CharacterRecognizer,
    TeamState,
    select_lineup,
)
from src.daily_flow.modules import hotel, hotel_cards, hotel_refresh, hotel_roster, hotel_special, hotel_strategy
from src.daily_flow.modules.hotel_catalog import (
    CATALYSTS,
    CURIOS,
    PRIVILEGE_CARDS,
    exact_item,
    resolve_catalyst,
    resolve_curio,
    resolve_privilege_card,
)


def _draw_empty_slot(frame, cx, cy):
    cv2.circle(frame, (cx, cy), 42, (200, 200, 200), 2)
    cv2.line(frame, (cx - 12, cy), (cx + 12, cy), (235, 235, 235), 3)
    cv2.line(frame, (cx, cy - 12), (cx, cy + 12), (235, 235, 235), 3)


def _draw_focus_arrow(frame, cx, cy):
    # 在圆槽正上方 y=cy-58..cy-48 画亮金色向下小箭头
    pts = np.array([[cx - 9, cy - 58], [cx + 9, cy - 58], [cx, cy - 48]], dtype=np.int32)
    cv2.fillPoly(frame, [pts], (185, 230, 245))


def _make_roster_frame(recog: CharacterRecognizer, roster_slugs, filled_slots=(), *, focused=None, register_ready=False):
    frame = np.full((1080, 1920, 3), 14, dtype=np.uint8)
    for idx, slug in enumerate(roster_slugs):
        r, c = divmod(idx, 4)
        x0, y0 = ROSTER_COLS[c], ROSTER_ROWS[r]
        av = cv2.resize(recog.avatars[slug], (100, 100))
        frame[y0 + 13:y0 + 113, x0 + 16:x0 + 116] = av
        el = cv2.resize(recog.elements[BY_SLUG[slug].element], (26, 26))
        frame[y0 + 4:y0 + 30, x0 + 4:x0 + 30] = el

    filled_map = dict(filled_slots)
    for idx, (cx, cy) in enumerate(HOTEL_SLOT_CENTERS):
        if idx in filled_map:
            av = cv2.resize(recog.avatars[filled_map[idx]], (68, 68))
            frame[cy - 34:cy + 34, cx - 34:cx + 34] = av
        else:
            _draw_empty_slot(frame, cx, cy)

    if focused is not None:
        cx, cy = HOTEL_SLOT_CENTERS[focused]
        _draw_focus_arrow(frame, cx, cy)

    if register_ready:
        for x0, y0, x1, y1 in hotel_roster.REGISTER_WINGS:
            frame[y0:y1, x0:x1] = (145, 205, 235)
    return frame


class HotelCatalogAndStrategyTests(unittest.TestCase):
    def test_hotel_tags_shown_for_lead_and_assist(self):
        for name, lead, assist in (
            ('侦探', ('低频', '直伤'), ('低频', '直伤')),
            ('法索', ('低频', '直伤'), ('低频', '治疗')),
            ('阿芙', ('破韧', '异常'), ('低频', '增益')),
            ('劳伦', ('破韧', '异常'), ('破韧', '增益')),
            ('尔阁', ('高频', '直伤'), ('高频', '增益')),
            ('灰姑娘', ('高频', '直伤'), ('高频', '直伤')),
            ('库拉蒂', ('低频', '直伤'), ('低频', '生存')),
            ('馨西亚二世', ('低频', '异常'), ('低频', '增益')),
            ('古科', ('低频', '异常'), ('低频', '增益')),
            ('格林', ('低频', '异常'), ('低频', '增益')),
            ('红蔷薇', ('低频', '直伤'), ('低频', '增益')),
            ('雷可司', ('高频', '异常'), ('高频', '异常')),
            ('边沁', ('高频', '异常'), ('高频', '异常')),
            ('咯噔队长', ('破韧', '直伤'), ('破韧', '增益')),
            ('考狄莱', ('破韧', '直伤'), ('破韧', '增益')),
            ('梭闪', ('高频', '直伤'), ('高频', '增益')),
            ('菲斯', ('低频', '异常'), ('低频', '生存')),
            ('摩戈', ('高频', '异常'), ('高频', '治疗')),
            ('汀思黎', ('低频', '异常'), ('破韧', '增益')),
            ('蓝舌', ('高频', '异常'), ('高频', '增益')),
        ):
            with self.subTest(name=name):
                info = resolve_character(name)
                self.assertEqual(info.hotel_tags, lead)
                self.assertEqual(info.hotel_assist_tags, assist)

    def test_character_without_assist_tags_keeps_original_tags(self):
        fields = vars(BY_SLUG['tinsley']).copy()
        del fields['hotel_assist_tags']
        info = CharacterInfo(**fields)
        self.assertEqual(info.hotel_card_tags(False), info.hotel_tags)

    def test_profile_counts_lead_once_and_healing_as_survival(self):
        team = TeamState('tinsley', ('tinsley', 'alf', 'firtho', 'morgane'), 'hotel_slots', 1.)
        self.assertEqual(hotel_strategy.build_profile(team).tag_weights,
                         {'低频': 5., '异常': 3., '增益': 1., '生存': 2., '高频': 1.})

    def test_catalyst_follows_lead_frequency(self):
        names = ('发烟硫', '沸腾矾', '淡红银')
        for lead, expected in (('detective-muninn', '沸腾矾'), ('argos', '发烟硫')):
            with self.subTest(lead=lead):
                team = TeamState(lead, (lead,), 'hotel_slots', 1.)
                choice = hotel_strategy.choose_card_index('催化剂', names, team)
                self.assertEqual(choice.matched_name, expected)
                self.assertNotEqual(choice.scores[0], choice.scores[1])

    def test_morgane_assist_favors_survival_catalyst(self):
        team = TeamState('cinderella', ('cinderella', 'morgane'), 'hotel_slots', 1.)
        names = ('焰中影', '车渠贝', '火欧珀')
        solo = TeamState('cinderella', ('cinderella',), 'hotel_slots', 1.)
        with_morgane = hotel_strategy.choose_card_index('催化剂', names, team)
        without_morgane = hotel_strategy.choose_card_index('催化剂', names, solo)
        # 协战治疗实际给生存牌加 4 分；伤害档仍允许其它卡得分更高。
        self.assertEqual(hotel_strategy.build_profile(team).tag_weights['生存'], 1.)
        self.assertEqual(with_morgane.scores[0] - without_morgane.scores[0], 4.)
        self.assertEqual(with_morgane.scores[2] - without_morgane.scores[2], 4.)
        self.assertEqual(hotel_strategy.choose_card_index('催化剂', names, team, mode='保守').matched_name, '焰中影')

    def test_reverse_binding_scores_also_protect_refresh(self):
        names = ('云母铀', '萃取钴', '暗淡蓝')
        params = dict(free_left=3, cost=20, tickets=200, preferred_track='技能')
        self.assertTrue(hotel_strategy.should_refresh('催化剂', names, **params).should_refresh)
        for name, bonus in (('训练的基础', 40), ('异常药剂测试', 40), ('饮鸩之鞭', 45)):
            with self.subTest(name=name):
                choice = hotel_strategy.choose_card_index('催化剂', names, owned=(name,), preferred_track='技能')
                self.assertIn('配' + name, choice.reason)
                base = hotel_strategy.choose_card_index('催化剂', names, preferred_track='技能')
                self.assertEqual(choice.scores[choice.index] - base.scores[choice.index], bonus)
                decision = hotel_strategy.should_refresh('催化剂', names, owned=(name,), **params)
                self.assertFalse(decision.should_refresh)
                self.assertIn('配' + name, decision.reason)

    def test_lineup_matches_preference_for_the_slot_being_filled(self):
        cards = [SimpleNamespace(slug=slug, row=0, col=i, level=40, score=1.)
                 for i, slug in enumerate(('tinsley', 'lorin', 'cynthia-ii', 'morgane'))]
        lead = select_lineup(cards, preferred_tags=('破韧',), size=1)
        self.assertEqual(lead[0].slug, 'lorin')
        pair = select_lineup(cards, desired=('劳伦',), preferred_tags=('生存',), size=2)
        self.assertEqual(pair[1].slug, 'morgane')

    def test_catalog_completeness_and_fuzzy_lookup(self):
        self.assertEqual(len(CATALYSTS), 102)
        self.assertEqual(len(PRIVILEGE_CARDS), 140)
        self.assertEqual(len(CURIOS), 28)
        self.assertEqual(resolve_catalyst('发烟硫').element, 'ignis')
        self.assertEqual(resolve_catalyst('熔融硫').tier, 2)
        self.assertEqual(resolve_catalyst('绿铜矿').trigger, 'crit')
        self.assertEqual(resolve_catalyst('千层山').trigger, 'break')
        self.assertEqual(resolve_catalyst('猛火油').trigger, 'side')
        self.assertEqual(resolve_catalyst('斑驳金').trigger, 'skill')
        self.assertEqual(resolve_catalyst('烟黄晶').trigger, 'any')
        self.assertEqual(resolve_catalyst('白莫桑').tier, 2)
        self.assertEqual(resolve_privilege_card('火海流淌').exclusive_char, 'cinderella')
        self.assertEqual(resolve_privilege_card('猎鹿时节').exclusive_char, 'detective-muninn')
        self.assertEqual(resolve_curio('双重灼烧').rarity, 4)
        # OCR 夹杂噪音或单字误差容错
        self.assertEqual(resolve_privilege_card('【火海流淌】').name, '火海流淌')
        self.assertEqual(resolve_curio('贪婪之口!').name, '贪婪之口')

    def test_three_tier_modes_and_synergies(self):
        # 1) 伤害档：重塑（同名 T1）与熔铸配对优先
        c_melt = hotel_strategy.choose_card_index(
            '催化剂', ('寒水方', '雷击铜', '千层山'), mode='伤害', owned=('熔融硫',),
        )
        self.assertEqual(c_melt.matched_name, '雷击铜')
        self.assertIn('熔铸:熔融硫->焦化铜', c_melt.reason)

        c_reshape = hotel_strategy.choose_card_index(
            '催化剂', ('发烟硫', '寒水方', '振钴华'), mode='伤害', owned=('发烟硫',),
        )
        self.assertEqual(c_reshape.matched_name, '发烟硫')
        self.assertIn('可重塑↑', c_reshape.reason)

        # 2) 点名跨卡联动
        p_syn = hotel_strategy.choose_card_index(
            '礼宾卡', ('午后秘话', '点燃苦艾', '药用铃兰'), mode='伤害', owned=('双重灼烧',),
        )
        self.assertEqual(p_syn.matched_name, '点燃苦艾')
        self.assertIn('联动:双重灼烧', p_syn.reason)

        # 3) 纪念品：伤害档「有伤害选伤害，没伤害选钱」
        m_dmg = hotel_strategy.choose_card_index(
            '纪念品', ('警用餐盒', '黄金壶', '饮鸩之鞭'), mode='伤害',
        )
        self.assertEqual(m_dmg.matched_name, '饮鸩之鞭')
        m_money = hotel_strategy.choose_card_index(
            '纪念品', ('警用餐盒', '下行债券', '黄金壶'), mode='伤害',
        )
        self.assertEqual(m_money.matched_name, '警用餐盒')
        m_shaker = hotel_strategy.choose_card_index(
            '纪念品', ('秘密雪克杯', '奥古利亚纪念币', '警用餐盒'), mode='伤害',
        )
        self.assertEqual(m_shaker.matched_name, '秘密雪克杯')
        m_pure_money = hotel_strategy.choose_card_index(
            '纪念品', ('守护吊坠', '下行债券', '黄金壶'), mode='伤害',
        )
        self.assertEqual(m_pure_money.matched_name, '黄金壶')
        # 保守档避开加受伤自残
        m_safe = hotel_strategy.choose_card_index(
            '纪念品', ('藏匿的尖刺', '金枝之剪', '黄金壶'), mode='保守',
        )
        self.assertEqual(m_safe.matched_name, '黄金壶')

        # 4) 礼宾卡三档 + 平衡档前期输出、成型后补保命
        p_dmg = hotel_strategy.choose_card_index(
            '礼宾卡', ('药用铃兰', '开幕示威', '玻璃人偶'), mode='伤害',
        )
        self.assertEqual(p_dmg.matched_name, '开幕示威')
        p_safe = hotel_strategy.choose_card_index(
            '礼宾卡', ('开幕示威', '玻璃人偶', '药用铃兰'), mode='保守',
        )
        self.assertEqual(p_safe.matched_name, '药用铃兰')
        p_bal_early = hotel_strategy.choose_card_index(
            '礼宾卡', ('药用铃兰', '开幕示威', '奇袭的回声'), mode='平衡', owned=('发烟硫',),
        )
        self.assertEqual(p_bal_early.matched_name, '开幕示威')
        p_bal_late = hotel_strategy.choose_card_index(
            '礼宾卡',
            ('开幕示威', '药用铃兰', '地窖新酒'),
            mode='平衡',
            owned=('发烟硫', '熔融硫', '开幕鸣铳', '地窖陈酿', '授勋仪式'),
        )
        self.assertEqual(p_bal_late.matched_name, '药用铃兰')

        # 5) 旧策略值迁移与运行面板已持牌摘要
        from src.daily_flow.modules import hotel_policy
        for old, new in (('输出优先', '伤害'), ('生存优先', '保守'), ('固定中间', '平衡')):
            cfg = {hotel_policy.MODE: old}
            self.assertTrue(hotel_policy.migrate_config({hotel_policy.MODE: old}, cfg))
            self.assertEqual(cfg[hotel_policy.MODE], new)
        self.assertEqual(hotel_policy.migrate_config({hotel_policy.MODE: '伤害'}, {hotel_policy.MODE: '伤害'}), [])
        # 旧键「催化剂流派」迁移为「伤害类型偏向」
        old_cfg = {hotel_policy.LEGACY_TRACK: '高频', hotel_policy.TRACK: '通用'}
        notes = hotel_policy.migrate_config({hotel_policy.LEGACY_TRACK: '高频'}, old_cfg)
        self.assertTrue(notes)
        self.assertEqual(old_cfg[hotel_policy.TRACK], '通用')
        self.assertNotIn(hotel_policy.LEGACY_TRACK, old_cfg)
        # 伤害类型偏向：普攻 / 技能 / 绝技
        c_norm = hotel_strategy.choose_card_index(
            '催化剂', ('斜长晶', '绿磷叶', '发烟硫'), mode='伤害', preferred_track='普攻',
        )
        self.assertEqual(c_norm.matched_name, '发烟硫')
        self.assertIn('偏向:普攻', c_norm.reason)
        c_burst = hotel_strategy.choose_card_index(
            '催化剂', ('发烟硫', '斜长晶', '绿磷叶'), mode='伤害', preferred_track='绝技',
        )
        self.assertEqual(c_burst.matched_name, '绿磷叶')
        # 最高优先级强绑定：已持催化剂 -> 契合礼宾卡 / 纪念品
        p_bind_n = hotel_strategy.choose_card_index(
            '礼宾卡', ('开幕示威', '手抄本·击打', '午后秘话'), mode='伤害', owned=('发烟硫',),
        )
        self.assertEqual(p_bind_n.matched_name, '手抄本·击打')
        self.assertIn('绑定:发烟硫(普攻)', p_bind_n.reason)
        p_bind_s = hotel_strategy.choose_card_index(
            '礼宾卡', ('开幕示威', '炼金药·生命', '午后秘话'), mode='伤害', owned=('斜长晶',),
        )
        self.assertEqual(p_bind_s.matched_name, '炼金药·生命')
        self.assertIn('绑定:斜长晶(生命)', p_bind_s.reason)
        m_bind_shield = hotel_strategy.choose_card_index(
            '纪念品', ('黄金壶', '警用餐盒', '加护勋章'), mode='保守', owned=('蛇杖石',),
        )
        self.assertEqual(m_bind_shield.matched_name, '加护勋章')
        self.assertIn('绑定:蛇杖石(护盾)', m_bind_shield.reason)
        # 陷阱纪念品绝不会被绑定覆盖
        m_trap = hotel_strategy.choose_card_index(
            '纪念品', ('下行债券', '贪婪之口', '强运纸牌'), mode='伤害', owned=('发烟硫',),
        )
        self.assertEqual(m_trap.matched_name, '强运纸牌')
        # 反向绑定：已持礼宾卡 -> 对应伤害类型催化剂
        c_rev = hotel_strategy.choose_card_index(
            '催化剂', ('发烟硫', '斜长晶', '绿磷叶'), mode='伤害', owned=('手抄本·秘术',),
        )
        self.assertEqual(c_rev.matched_name, '斜长晶')
        self.assertIn('配礼宾(技能)', c_rev.reason)

    def test_should_refresh_rules_and_protection_locks(self):
        sr = hotel_strategy.should_refresh
        # 无免费/剩余次数 / 超上限 / 余额不足 / 超费用 / 持挥金如土 / 未全识别：绝不盲刷
        self.assertFalse(sr('纪念品', ('下行债券', '贪婪之口', '贵宾服务礼单'), free_left=0).should_refresh)
        self.assertFalse(sr('纪念品', ('下行债券', '贪婪之口', '贵宾服务礼单'), free_left=1, refresh_used=3).should_refresh)
        self.assertFalse(sr('纪念品', ('下行债券', '贪婪之口', '贵宾服务礼单'), free_left=1, cost=20, tickets=10).should_refresh)
        self.assertFalse(sr('纪念品', ('下行债券', '贪婪之口', '贵宾服务礼单'), free_left=1, cost=20, tickets=None).should_refresh)
        self.assertFalse(sr('纪念品', ('下行债券', '贪婪之口', '贵宾服务礼单'), free_left=1, cost=60, tickets=200).should_refresh)
        self.assertFalse(sr('纪念品', ('下行债券', '贪婪之口', '贵宾服务礼单'), free_left=1, cost=20, tickets=200, owned=('挥金如土',)).should_refresh)
        self.assertFalse(sr('纪念品', ('下行债券', '未识别', '贵宾服务礼单'), free_left=1).should_refresh)
        # 必刷：全是陷阱
        d_trap = sr('纪念品', ('下行债券', '贪婪之口', '贵宾服务礼单'), free_left=1, mode='伤害')
        self.assertTrue(d_trap.should_refresh)
        # 保护锁：优先牌名 / 重塑或熔铸 / 强绑定 / 专属卡 / 秘密雪克杯&警用餐盒
        self.assertFalse(sr('纪念品', ('下行债券', '贪婪之口', '黄金壶'), free_left=1, priority=('黄金壶',)).should_refresh)
        self.assertFalse(sr('催化剂', ('寒水方', '雷击铜', '千层山'), free_left=1, mode='伤害',
                            owned=('熔融硫',), preferred_track='技能').should_refresh)
        # 非最高分候选命中可重塑保护锁时同样不得刷新
        d_reshape_low = sr('催化剂', ('火欧珀', '斜长晶', '绿磷叶'), free_left=1, mode='伤害',
                           owned=('火欧珀',), preferred_track='普攻')
        self.assertFalse(d_reshape_low.should_refresh)
        self.assertIn('火欧珀', d_reshape_low.reason)
        self.assertFalse(sr('礼宾卡', ('午后秘话', '手抄本·击打', '药用铃兰'), free_left=1,
                            mode='伤害', owned=('发烟硫',)).should_refresh)
        cindy = TeamState('cinderella', ('cinderella',), 'hotel_slots', 0.95)
        self.assertFalse(sr('礼宾卡', ('午后秘话', '药用铃兰', '火海流淌'), team=cindy, free_left=1, mode='伤害').should_refresh)
        self.assertFalse(sr('纪念品', ('守护吊坠', '祈梦之罟', '秘密雪克杯'), free_left=1, mode='伤害').should_refresh)
        self.assertFalse(sr('纪念品', ('守护吊坠', '祈梦之罟', '警用餐盒'), free_left=1, mode='伤害').should_refresh)
        # 反向绑定（未持有强运纸牌时也不应 UnboundLocalError）
        c_dot = hotel_strategy.choose_card_index('催化剂', ('寒水方', '红玛瑙', '千层山'), mode='伤害', owned=('噩梦侵蚀',))
        self.assertIn('配噩梦侵蚀', c_dot.reason)
        c_freq = hotel_strategy.choose_card_index('催化剂', ('寒水方', '斜长晶', '千层山'), mode='伤害', owned=('训练的基础',))
        self.assertIn('配训练的基础', c_freq.reason)
        c_abn = hotel_strategy.choose_card_index('催化剂', ('寒水方', '云母铀', '千层山'), mode='伤害', owned=('异常药剂测试',))
        self.assertIn('配异常药剂测试', c_abn.reason)
        c_whip = hotel_strategy.choose_card_index('催化剂', ('寒水方', '发烟硫', '千层山'), mode='伤害', owned=('饮鸩之鞭',))
        self.assertIn('配饮鸩之鞭', c_whip.reason)
        # 非法伤害类型偏向修正需写入 migration note 以便落盘
        from src.daily_flow.modules import hotel_policy
        bad_cfg = {hotel_policy.TRACK: '旧无效值'}
        bad_notes = hotel_policy.migrate_config(bad_cfg, bad_cfg)
        self.assertEqual(bad_cfg[hotel_policy.TRACK], '通用')
        self.assertTrue(bad_notes)
        # 低分 / 不匹配偏向 -> 刷
        self.assertTrue(sr('催化剂', ('斜长晶', '寒水方', '振钴华'), free_left=1, mode='伤害', preferred_track='普攻').should_refresh)
        self.assertTrue(sr('纪念品', ('守护吊坠', '祈梦之罟', '苦修之路'), free_left=1, mode='伤害').should_refresh)
        self.assertTrue(sr('礼宾卡', ('药用铃兰', '安神的草药', '加护之盾'), free_left=1, mode='伤害').should_refresh)
        # 旧「自动使用免费刷新」迁移为「自动刷新三选一」= False（不直接转为付费授权）
        ref_cfg = {'自动使用免费刷新': True}
        ref_notes = hotel_policy.migrate_config(ref_cfg, ref_cfg)
        self.assertIs(ref_cfg['自动刷新三选一'], False)
        self.assertNotIn('自动使用免费刷新', ref_cfg)
        self.assertTrue(ref_notes)
        # 主控满 3 槽：优选同名重塑/熔铸/协战，无关新主控卡降权标记「主控满3槽」；三张全无关新主控卡触发刷新
        full_lead = ('发烟硫', '斜长晶', '绿磷叶')
        c_slot_reshape = hotel_strategy.choose_card_index(
            '催化剂', ('云母铀', '寒水方', '发烟硫'), mode='伤害', owned=full_lead,
        )
        self.assertEqual(c_slot_reshape.matched_name, '发烟硫')
        self.assertIn('可重塑↑', c_slot_reshape.reason)
        self.assertLess(c_slot_reshape.scores[0], 25.0)
        c_slot_assist = hotel_strategy.choose_card_index(
            '催化剂', ('云母铀', '寒水方', '红玛瑙'), mode='伤害', owned=full_lead,
        )
        self.assertEqual(c_slot_assist.matched_name, '红玛瑙')
        d_full = sr('催化剂', ('云母铀', '辰砂泥', '振钴华'), free_left=1, cost=20, tickets=200,
                    mode='伤害', owned=full_lead)
        self.assertTrue(d_full.should_refresh)
        self.assertIn('满3槽', d_full.reason)
        # 达标好牌 -> 不刷
        self.assertFalse(sr('纪念品', ('守护吊坠', '饮鸩之鞭', '黄金壶'), free_left=1, mode='伤害').should_refresh)
        self.assertIn('前期凑牌中', hotel_strategy.owned_summary(('发烟硫', '开幕示威')))
        done_summary = hotel_strategy.owned_summary(('发烟硫', '熔融硫', '开幕鸣铳', '地窖陈酿', '授勋仪式', '黄金壶'))
        self.assertIn('催2(主控1/3) / 礼3 / 纪1（核心已成型）', done_summary)
        self.assertIn('发烟硫、熔融硫', done_summary)

    def test_current_privilege_names_and_exact_ocr(self):
        for name in ('爵士大调', '双重升华', '摸奖轮盘', '满载而归', '快马加鞭', '开幕礼花'):
            self.assertEqual(exact_item('礼宾卡', name).name, name)
        for shown, canonical in (
                ('烧录唱片', '刻录唱片'), ('齿轮啮合', '齿轮咬合'), ('默默成长', '隐秘的成长'),
                ('多工作业', '多线程工作'), ('转动扳手', '拧动扳手'),
                ('【手 抄本･直击】', '手抄本·直击')):
            self.assertEqual(exact_item('礼宾卡', shown).name, canonical)
        self.assertIsNone(exact_item('礼宾卡', '手抄本·直记'))
        for kind, read, name in (('催化剂', '雾淞晶', '雾凇晶'), ('礼宾卡', '甲冑洞穿', '甲胄洞穿'), ('礼宾卡', '荣誉的決斗', '荣誉的决斗'),
                                 ('纪念品', '奧古利亚纪念币', '奥古利亚纪念币'), ('纪念品', '黃金壶', '黄金壶')):
            self.assertEqual(exact_item(kind, read).name, name)    # 真的文字识别会读成左边这样
        self.assertIsNone(exact_item('礼宾卡', '详情刻录唱片'))

    def test_current_card_name_is_ranked_not_treated_as_an_unknown(self):
        team = TeamState('cinderella', ('cinderella',), 'hotel_slots', .95)
        choice = hotel_strategy.choose_card_index('礼宾卡', ('刻录唱片','午后秘话','玻璃人偶'), team)
        self.assertEqual((choice.index, choice.matched_name), (0, '刻录唱片'))
        self.assertGreater(choice.scores[0], choice.scores[1])

    def test_strategy_prefers_active_character_element_and_exclusive_cards(self):
        cindy_team = TeamState(
            active='cinderella',
            members=('cinderella', 'tinsley', 'cynthia-ii', 'firtho'),
            source='hotel_slots',
            confidence=0.92,
        )
        # 灰姑娘（燃烧/高频/直伤）应优先选「发烟硫」(左卡 0) 而非「寒水方」(凝结低频) /「焦化铜」(电激破韧)
        c1 = hotel_strategy.choose_card_index('催化剂', ('发烟硫', '寒水方', '焦化铜'), team=cindy_team)
        self.assertTrue(c1.used_strategy)
        self.assertEqual(c1.index, 0)

        # 礼宾卡含主控专属「火海流淌」(右卡 2) 压倒普通卡和其他未上阵角色专属卡「再看一次烟火」
        p1 = hotel_strategy.choose_card_index('礼宾卡', ('再看一次烟火', '午后秘话', '火海流淌'), team=cindy_team)
        self.assertTrue(p1.used_strategy)
        self.assertEqual(p1.index, 2)

        # 负面纪念品（左卡「下行债券」）必须被规避，转选右卡「双重灼烧」
        m1 = hotel_strategy.choose_card_index('纪念品', ('下行债券', '贪婪之口', '双重灼烧'), team=cindy_team)
        self.assertTrue(m1.used_strategy)
        self.assertEqual(m1.index, 2)

    def test_repeated_picks_have_diminishing_returns(self):
        def bonus(count):
            return hotel_strategy.build_profile(None, picked_tags=['高频'] * count).tag_weights['高频']
        self.assertEqual(tuple(bonus(n) for n in (1, 2, 3, 20)), (2.0, 3.0, 3.5, 3.5))

    def test_unread_titles_are_not_ranked_as_neutral_picks(self):
        choice = hotel_strategy.choose_card_index('纪念品', ('下行债券', '下行某券', '损坏的时间'))
        self.assertEqual(choice.index, 2)
        self.assertEqual(choice.matched_name, '损坏的时间')
        choice = hotel_strategy.choose_card_index('纪念品', ('未识别', '下行债券', '未读出'))
        self.assertEqual(choice.index, 0)
        self.assertFalse(choice.used_strategy)

    def test_selection_history_matches_card_type_and_slot_once(self):
        task = SimpleNamespace()
        names = ('发烟硫', '寒水方', '焦化铜')
        hotel_strategy.remember_selection(task, '催化剂', 506, names, 0)
        self.assertEqual(hotel_strategy.consume_selection_tags(task, ('催化剂', 960)), ())
        hotel_strategy.remember_selection(task, '催化剂', 506, names, 0)
        self.assertEqual(hotel_strategy.consume_selection_tags(task, ('催化剂', 506)), ('高频', '直伤'))
        self.assertEqual(hotel_strategy.consume_selection_tags(task, ('催化剂', 506)), ())
        hotel_strategy.remember_selection(task, '催化剂', 506, ('发烟硫', '', '焦化铜'), 0)
        self.assertEqual(hotel_strategy.consume_selection_tags(task, ('催化剂', 506)), ())

    def test_unknown_names_fallback_to_default_slot(self):
        c = hotel_strategy.choose_card_index('催化剂', ('未知A', '未知B', '未知C'))
        self.assertFalse(c.used_strategy)
        self.assertEqual(c.index, 1)
        m = hotel_strategy.choose_card_index('纪念品', ('未知A', '未知B', '未知C'))
        self.assertFalse(m.used_strategy)
        self.assertEqual(m.index, 0)


class HotelRosterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.recog = CharacterRecognizer()
        cls.roster_slugs = [
            'cinderella', 'tinsley', 'detective-muninn', 'cynthia-ii',
            'cordelia', 'gratia', 'firtho', 'morgane',
        ]

    def setUp(self):
        self.task = SimpleNamespace(ocr=Mock(), config={}, info_set=Mock())
        self.ocr_map = {
            hotel_roster.ROSTER_HEADER_BOX: ('选择角色',),
            hotel_roster.LEAD_LABEL_BOX: ('主控角色',),
            hotel_roster.REGISTER_LABEL_BOX: ('登记入住',),
        }
        self.enterContext(
            patch.object(hotel_roster, '_read', side_effect=lambda _f, _t, *box: self.ocr_map.get(box, ()))
        )

    def test_roster_can_be_off_and_a_typed_lineup_needs_avatars(self):
        frame = _make_roster_frame(self.recog, self.roster_slugs, focused=0)
        self.assertIsNone(hotel_roster.roster_action(frame, self.task, recognizer=self.recog))
        self.task.config.update({hotel_roster.CFG_AUTO_ROSTER: True, hotel_roster.CFG_LINEUP: '灰姑娘,汀思黎'})
        decision = hotel_roster.roster_action(frame, self.task, recognizer=SimpleNamespace(avatars={}))
        self.assertEqual(decision.status, 'unavailable')
        self.assertIsNone(decision.action)

    def test_step_by_step_placement_focus_and_verification(self):
        desired = ['灰姑娘', '汀思黎', '馨西亚二世', '法索']
        # 1. 空槽 + 焦点在 1 号槽 → 选 1 号位灰姑娘卡片
        unknown = _make_roster_frame(self.recog, self.roster_slugs)
        for arrows in ((), (0, 1)):
            for i in arrows:
                _draw_focus_arrow(unknown, *HOTEL_SLOT_CENTERS[i])
            blocked = hotel_roster.plan_roster_step(unknown, self.task, recognizer=self.recog, desired=desired)
            self.assertEqual(blocked.status, 'blocked')
            self.assertIsNone(blocked.action)
        f0 = _make_roster_frame(self.recog, self.roster_slugs, filled_slots=(), focused=0)
        d0 = hotel_roster.plan_roster_step(f0, self.task, recognizer=self.recog, desired=desired)
        self.assertEqual(d0.status, 'select_card')
        self.assertEqual(d0.action[0], '上阵1号位灰姑娘')

        # 2. 1 号位已上阵灰姑娘，但焦点跑到 3 号槽 → 先把焦点切回 2 号槽
        f1_wrong_focus = _make_roster_frame(self.recog, self.roster_slugs, filled_slots=((0, 'cinderella'),), focused=2)
        d1 = hotel_roster.plan_roster_step(f1_wrong_focus, self.task, recognizer=self.recog, desired=desired)
        self.assertEqual(d1.status, 'focus_slot')
        self.assertEqual(d1.action, ('选中2号槽位', HOTEL_SLOT_CENTERS[1]))

        # 3. 1 号位放错了角色（侦探而非灰姑娘）→ 点清空按钮重置
        f_wrong = _make_roster_frame(self.recog, self.roster_slugs, filled_slots=((0, 'detective-muninn'),), focused=1)
        dw = hotel_roster.plan_roster_step(f_wrong, self.task, recognizer=self.recog, desired=desired)
        self.assertEqual(dw.status, 'clear_slots')
        self.assertEqual(dw.action, ('清空编队', HOTEL_CLEAR_BUTTON))

        # 4. 4 槽全部核验到位 + 登记按钮激活 → 返回完整 TeamState 与登记动作
        f_done = _make_roster_frame(
            self.recog,
            self.roster_slugs,
            filled_slots=((0, 'cinderella'), (1, 'tinsley'), (2, 'cynthia-ii'), (3, 'firtho')),
            register_ready=True,
        )
        dd = hotel_roster.plan_roster_step(f_done, self.task, recognizer=self.recog, desired=desired, auto_register=True)
        self.assertEqual(dd.status, 'register')
        self.assertEqual(dd.action, ('选人登记入住', HOTEL_REGISTER_BUTTON))
        self.assertIsNotNone(dd.team)
        self.assertEqual(dd.team.active, 'cinderella')
        self.assertEqual(dd.team.members, ('cinderella', 'tinsley', 'cynthia-ii', 'firtho'))

        # 5. 关闭自动登记 → 返回 ready（给外部脚本接管）
        dd_hold = hotel_roster.plan_roster_step(f_done, self.task, recognizer=self.recog, desired=desired, auto_register=False)
        self.assertEqual(dd_hold.status, 'ready')
        self.assertIsNone(dd_hold.action)
        self.assertEqual(dd_hold.team.active, 'cinderella')

    def test_strict_desired_blocks_on_missing_character(self):
        f0 = _make_roster_frame(self.recog, self.roster_slugs)
        d = hotel_roster.plan_roster_step(f0, self.task, recognizer=self.recog, desired=['雷可司', '灰姑娘'], strict_desired=True)
        self.assertEqual(d.status, 'blocked')
        self.assertEqual(d.missing, ('雷可司',))


class HotelSmartSouvenirAndFlowIntegrationTests(unittest.TestCase):
    def test_smart_souvenir_avoids_negative_left_card_and_confirms_right_card(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        for x, _ in hotel_special.SOUVENIR_CENTERS:
            frame[780:800, x - 4:x + 4] = 230
            frame[530:630, x - 100:x + 100] = 200
        labels = {
            hotel_special.ROOM_TITLE: ('纪念品选择',),
            (1345, 29, 1479, 87): ('查看纪念品',),
            hotel_special.CHOICE_LABEL: ('确认',),
            (516 - 126, 390, 516 + 126, 485): ('下行债券',),
            (965 - 126, 390, 965 + 126, 485): ('贪婪之口',),
            (1413 - 126, 390, 1413 + 126, 485): ('双重灼烧',),
        }
        task = SimpleNamespace(
            ocr=Mock(),
            config={hotel_strategy.CFG_SMART_CARDS: True},
            info_set=Mock(),
            _hotel_team=TeamState('cinderella', ('cinderella', 'tinsley', 'cynthia-ii', 'firtho'), 'hotel_slots', 0.9),
        )
        with patch.object(hotel_special, '_read', side_effect=lambda _f, _t, *r: labels.get(r, ())):
            self.assertEqual(hotel_special.free_souvenir(frame, task), ('选择纪念品', (1413, 580)))
            task.config[hotel_strategy.CFG_SMART_CARDS] = False
            self.assertEqual(hotel_special.free_souvenir(frame, task), ('选择纪念品', (516, 580)))
            # 点亮右卡边缘 + 金色 F 确认
            for x in (1237, 1577):
                frame[270:403, x:x + 9] = 235
            frame[960:1016, 1580:1848] = (190, 220, 240)
            frame[976:1000, 1679:1699] = 28
            labels[hotel_special.CHOICE_LABEL] = ('F', '确认')
            self.assertEqual(hotel_special.free_souvenir(frame, task, selected_x=1413),
                             ('确认纪念品', hotel_special.CHOICE_CONFIRM))

    def test_souvenir_refresh_uses_shared_reader_and_respects_paid_authorization(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        labels = {
            hotel_special.ROOM_TITLE: ('纪念品选择',),
            (1345, 29, 1479, 87): ('查看纪念品',),
            hotel_special.CHOICE_LABEL: ('确认',),
            hotel_refresh.REFRESH_BTN_BOX: ('R刷新',),
            hotel_refresh.REFRESH_INFO_BOX: ('20|剩余次数：3/3',),
            hotel_refresh.TICKET_BALANCE_BOX: ('200',),
        }
        for (x, _), name in zip(hotel_special.SOUVENIR_CENTERS, ('下行债券', '贪婪之口', '双重灼烧')):
            frame[780:800, x - 4:x + 4] = 230
            frame[530:630, x - 100:x + 100] = 200
            labels[x - 126, 390, x + 126, 485] = (name,)
        x, y, r, _ = hotel_refresh.REFRESH_BORDER_BOX
        frame[y:y + 2, x + 10:r - 10] = (140, 205, 225)
        task = SimpleNamespace(ocr=Mock(), config={hotel_strategy.CFG_SMART_CARDS: True,
                                                  hotel_strategy.CFG_AUTO_REFRESH: True})
        read = lambda _f, _t, *r: labels.get(r, ())
        with (patch.object(hotel_special, '_read', side_effect=read),
              patch.object(hotel_refresh, '_read', side_effect=read),
              patch.object(hotel_strategy, 'should_refresh', return_value=SimpleNamespace(
                  should_refresh=True, reason='测试')) as decision):
            self.assertEqual(hotel_special.free_souvenir(frame, task), ('刷新纪念品', hotel_refresh.REFRESH_POINT))
            self.assertEqual(decision.call_args.kwargs['cost'], 20)
            self.assertEqual(decision.call_args.kwargs['tickets'], 200)
            decision.reset_mock()
            labels[hotel_refresh.TICKET_BALANCE_BOX] = ('10',)
            self.assertEqual(hotel_special.free_souvenir(frame, task)[0], '选择纪念品')
            decision.assert_not_called()
            labels[hotel_refresh.TICKET_BALANCE_BOX] = ('200',)
            task.config[hotel_strategy.CFG_AUTO_REFRESH] = False
            self.assertEqual(hotel_special.free_souvenir(frame, task)[0], '选择纪念品')
            decision.assert_not_called()

    def test_priority_souvenir_is_not_discarded_by_refresh(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        labels = {
            hotel_special.ROOM_TITLE: ('纪念品选择',),
            (1345, 29, 1479, 87): ('查看纪念品',),
            hotel_special.CHOICE_LABEL: ('确认',),
            hotel_refresh.REFRESH_BTN_BOX: ('R刷新',),
            hotel_refresh.TICKET_BALANCE_BOX: ('200',),
        }
        for (x, _), name in zip(hotel_special.SOUVENIR_CENTERS, ('祈梦之罟', '守护吊坠', '公正之秤')):
            frame[780:800, x - 4:x + 4] = 230
            frame[530:630, x - 100:x + 100] = 200
            labels[x - 126, 390, x + 126, 485] = (name,)
        x, y, r, _ = hotel_refresh.REFRESH_BORDER_BOX
        frame[y:y + 2, x + 10:r - 10] = (140, 205, 225)
        task = SimpleNamespace(ocr=Mock(), _hotel_team=hotel.hotel_team.DEFAULT,
                               config={hotel_strategy.CFG_SMART_CARDS: True,
                                       hotel_strategy.CFG_AUTO_REFRESH: True})
        from src.daily_flow.modules import hotel_policy
        read = lambda _f, _t, *r: labels.get(r, ())
        with (patch.object(hotel_special, '_read', side_effect=read),
              patch.object(hotel_refresh, '_read', side_effect=read)):
            for cost in (20, 0):
                with self.subTest(cost=cost):
                    labels[hotel_refresh.REFRESH_INFO_BOX] = (f'{cost}|剩余次数：3/3',)
                    # 同一组低分牌、未命中优先牌仍应允许刷新。
                    task.config[hotel_policy.WISHLIST] = '强运纸牌'
                    self.assertEqual(hotel_special.free_souvenir(frame, task),
                                     ('刷新纪念品', hotel_refresh.REFRESH_POINT))
                    # 命中时初次与复核都使用真实评分器，不能返回刷新。
                    task.config[hotel_policy.WISHLIST] = '祈梦之罟'
                    for _ in range(2):
                        self.assertEqual(hotel_special.free_souvenir(frame, task)[0], '选择纪念品')

    def test_run_hotel_performs_roster_selection_and_passes_team_to_card_scoring(self):
        self._run_roster('最低')

    def test_unconfirmed_highest_difficulty_stops_before_roster_input(self):
        for mode in ('最高', '最高-X'):
            self._run_roster(mode)

    def _run_roster(self, mode):
        team = TeamState('cinderella', ('cinderella', 'tinsley', 'cynthia-ii', 'firtho'), 'hotel_slots', 0.95)
        decisions = {
            'roster1': hotel_roster.RosterDecision(True, 'select_card', ('上阵1号位灰姑娘', (106, 185)), reason='上阵1号位'),
            'roster_done': hotel_roster.RosterDecision(True, 'register', ('选人登记入住', HOTEL_REGISTER_BUTTON), team=team, reason='完成'),
        }
        scenes = [('roster1', None, None)] * 5 + [('roster_done', None, None)] * 5 + [('paid', (1, 8), 'I')] * 4
        frames = iter(scenes)
        now = [0.0]
        actions = []
        window = SimpleNamespace(hwnd=21)
        task = SimpleNamespace(
            config={'旅馆难度': mode, hotel_roster.CFG_AUTO_ROSTER: True, hotel_roster.CFG_AUTO_REGISTER: True},
            executor=SimpleNamespace(feature_set=object(), method=SimpleNamespace(hwnd_window=window)),
            next_frame=lambda: next(frames, ('paid', (1, 8), 'I')),
            sleep=lambda n: now.__setitem__(0, now[0] + n),
            check_exit_policy=lambda: None,
            info_set=Mock(),
        )
        native = SimpleNamespace(
            size=(1920, 1080), hwnd_window=window, target=21, check=lambda: None,
            send_reward_esc=lambda guard: actions.append('esc'),
            hotel_scroll=lambda guard, n, v: 0,
            click_client=lambda label, pt, guard: (guard(), actions.append(label)),
            activity_keys=lambda keys, sec, guard, release_when=None: actions.append(keys[0]),
        )
        lease = SimpleNamespace(assert_valid=lambda: None)
        journal = SimpleNamespace(assert_clear=lambda: None)
        with (
            patch.object(hotel, 'FrameGate', return_value=SimpleNamespace(accept=lambda f, *a, **kw: f)),
            patch.object(hotel, 'monotonic', side_effect=lambda: now[0]),
            patch.object(hotel, 'check_key_runtime'),
            patch.object(hotel.hotel_fight, 'RoomPlayer', return_value=SimpleNamespace(clock=False, step=lambda *a: {'page': 'unknown'})),
            patch.object(hotel.fight_icon, 'visible', return_value=False),
            patch.object(hotel.hotel_roster, 'roster_action', side_effect=lambda f, *a, **kw: decisions.get(f[0])),
            patch.object(hotel.hotel_entry, 'entry_action', return_value=None),
            patch.object(hotel.hotel_door, 'room_evidence', side_effect=lambda f, *a: f[1:]),
            patch.object(hotel.hotel_special, 'stop_reason', side_effect=lambda f, *a: '停止' if f[0] == 'paid' else None),
        ):
            msg = hotel.run_hotel(task, native, lease, journal)
        if mode != '最低':
            self.assertIn('最高', msg)
            self.assertEqual(actions, [])
            return
        self.assertEqual(msg, '停止')
        self.assertEqual(actions, ['hotel_上阵1号位灰姑娘', 'hotel_选人登记入住'])
        self.assertEqual(task._hotel_team, team)


if __name__ == '__main__':
    unittest.main()
