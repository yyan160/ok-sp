"""希尔伯特旅馆全量随机事件策略（40 事件 / 96 选项）与通用对话/选项选择器离线单测。"""
import csv
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow.char_recog import TeamState
from src.daily_flow.modules import hotel_event_strategy as evs
from src.daily_flow.modules import hotel_special as special

DATA_DIR = Path(os.environ['OKSP_HOTEL_DATA_DIR']) if os.environ.get('OKSP_HOTEL_DATA_DIR') else None


class EventCatalogCoverageTests(unittest.TestCase):
    def test_covers_all_40_events_and_96_options_from_reference_data(self):
        self.assertEqual(len(evs.EVENTS), 40)
        self.assertEqual(sum(len(e.options) for e in evs.EVENTS), 96)

        scopes = {}
        for ev in evs.EVENTS:
            scopes[ev.scope] = scopes.get(ev.scope, 0) + 1
        self.assertEqual(
            scopes,
            {'三主题通用': 25, '辉煌岁月': 5, '窃语与秘辛': 5, '摩登时代': 5},
        )
        if DATA_DIR is None or not (DATA_DIR / '随机事件40.json').is_file():
            return

        ref_json = json.loads((DATA_DIR / '随机事件40.json').read_text(encoding='utf-8'))
        with (DATA_DIR / '事件建议96.csv').open(encoding='utf-8-sig') as f_adv:
            ref_adv = list(csv.DictReader(f_adv))
        with (DATA_DIR / '随机事件选项96.csv').open(encoding='utf-8-sig') as f_opt:
            ref_opt = list(csv.DictReader(f_opt))
        self.assertEqual(len(ref_json), 40)
        self.assertEqual(len(ref_adv), 96)
        self.assertEqual(len(ref_opt), 96)

        ref_keys = {
            (ev['id'], evs.normalize_event_text(c['name']))
            for ev in ref_json
            for c in ev['choices']
        }
        our_keys = set(evs.OPTIONS_BY_KEY.keys())
        self.assertEqual(our_keys, ref_keys)

        # 校验标签和建议字段与参考 CSV 完全一致。
        for row in ref_adv:
            key = (row['事件编号'], evs.normalize_event_text(row['选项']))
            info = evs.OPTIONS_BY_KEY[key]
            self.assertEqual(info.advice, row['建议'], msg=f'{row["事件编号"]} / {row["选项"]}')
            expected_marks = tuple(m for m in row['选项标签'].split('、') if m)
            self.assertEqual(info.marks, expected_marks, msg=f'{row["事件编号"]} / {row["选项"]}')


class EventScoringRulesTests(unittest.TestCase):
    def test_every_event_with_recommended_option_picks_recommended(self):
        for ev in evs.EVENTS:
            has_rec = any(op.advice == '推荐' for op in ev.options)
            if not has_rec:
                continue
            opts = [op.option for op in ev.options]
            # 反转选项顺序确认不会依赖固定索引。
            reversed_opts = list(reversed(opts))
            choice = evs.choose_event_option(
                reversed_opts,
                speaker=ev.speakers[0] if ev.speakers else None,
                line=ev.keywords[0] if ev.keywords else None,
            )
            self.assertTrue(choice.used_strategy, msg=ev.title)
            self.assertEqual(choice.event_id, ev.event_id, msg=ev.title)
            picked = evs.OPTIONS_BY_KEY[(ev.event_id, evs.normalize_event_text(choice.matched_option))]
            self.assertEqual(picked.advice, '推荐', msg=f'{ev.title} 误选了 {picked.option}')

    def test_avoids_cost_gamble_no_reward_and_spend_trap(self):
        cases = (
            # (speaker, options, expected)
            ('旅馆的女仆', ['我偏要回头！', '为什么', '不要回头。'], '不要回头。'),
            ('黛芬女士', ['玫瑰', '月季', '委婉拒绝'], '委婉拒绝'),
            ('旅馆保全', ['配合调查', '拒绝开门'], '拒绝开门'),
            ('前台服务人员', ['特别满意', '相当满意', '满意'], '满意'),
            ('维修部员工', ['修理吊灯', '修理莲蓬头', '修理床铺'], '修理床铺'),
            ('投资顾问', ['高风险的期货', '中风险的指数', '低风险的债券'], '低风险的债券'),
            ('邻国走私者', ['看看窗外', '翻找浴室', '搜寻书桌'], '搜寻书桌'),
            ('保险推销员', ['尊享保险', '基础保险', '哈哈哈，我不买'], '哈哈哈，我不买'),
            ('旅馆服务员', ['闭口不提', '告知服务员'], '告知服务员'),
            ('旅馆服务员', ['纪念品代金券', '费用减免', '礼宾卡'], '礼宾卡'),
            ('鬼鬼祟祟的声音', ['矿石', '古董', '你找错人了'], '你找错人了'),
            ('狂热的崇拜者', ['别的女王更伟大', '伟大的玛丽女王', '还是算了'], '还是算了'),
            ('畏畏缩缩的工人', ['安抚工人', '尽快离开'], '尽快离开'),
            ('神智不清的病人', ['追问', '求助服务人员', '挂断'], '挂断'),
            ('礼品商店服务员', ['贵有贵的道理', '便宜的没中也不亏', '正常购物就可以了'], '正常购物就可以了'),
            ('自恃的贵族', ['我赌女王是对的', '我赌女王是错的'], '我赌女王是错的'),
            ('行李寄存处', ['华贵行李箱', '破旧行李箱'], '破旧行李箱'),
            ('陷入爱河之人', ['你的爱人在隔壁', '呼叫旅馆前台'], '呼叫旅馆前台'),
            ('神秘商客', ['最高难度', '有点挑战性', '简单的就好'], '简单的就好'),
            ('陌生的老者', ['继续拨号', '挂断电话'], '挂断电话'),
            ('旅馆经理', ['237号', '217号'], '217号'),
        )
        for speaker, options, expected in cases:
            with self.subTest(speaker=speaker, options=options):
                choice = evs.choose_event_option(options, speaker=speaker)
                self.assertEqual(options[choice.index], expected, msg=choice.reason)
                self.assertTrue(choice.used_strategy)
                self.assertIn(expected, choice.reason)

    def test_hell_chef_default_and_preference_tuning(self):
        c_default = evs.choose_event_option(['食肉者狂欢', '减脂沙拉'], speaker='地狱厨神')
        self.assertEqual(c_default.matched_option, '食肉者狂欢')
        c_survival = evs.choose_event_option(
            ['食肉者狂欢', '减脂沙拉'], speaker='地狱厨神', preferred_tags=('生存',),
        )
        self.assertEqual(c_survival.matched_option, '减脂沙拉')
        cindy_team = TeamState('cinderella', ('cinderella',), 'hotel_slots', 0.9)
        c_team = evs.choose_event_option(
            ['减脂沙拉', '食肉者狂欢'], speaker='地狱厨神', team=cindy_team,
        )
        self.assertEqual(c_team.matched_option, '食肉者狂欢')

    def test_ocr_noise_and_traditional_characters_match_safely(self):
        choice = evs.choose_event_option(
            ['「我偏要回頭！」', '爲什麽', '不要回頭。'],
            speaker='旅館的女僕',
        )
        self.assertEqual(choice.index, 2)
        self.assertEqual(choice.event_id, 'hotel-event-205')
        self.assertTrue(choice.used_strategy)

    def test_unknown_event_uses_safe_heuristic_and_avoids_spending(self):
        choice = evs.choose_event_option(['立即购买神秘礼包', '挂断离开'])
        self.assertEqual(choice.index, 1)
        self.assertFalse(choice.used_strategy)


class GenericDialogueAndOptionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.task = SimpleNamespace(ocr=Mock(return_value=[]), info_set=Mock())
        self.labels = {
            (36, 88, 213, 185): ('进度', '3/12'),
            special.EVENT_DIALOGUE_SPEAKER: ('旅馆的女仆',),
            special.EVENT_DIALOGUE_LINE: ('亲爱的客人，您需要我复述一下入住旅馆的注意事项吗？',),
        }
        self.enterContext(
            patch.object(special, '_read', side_effect=lambda _f, _t, *r: self.labels.get(r, ()))
        )

    @staticmethod
    def _word(name, x, y, w=200, h=40):
        # 传入逻辑 1920x1080 坐标，换算回 2x 放大裁图坐标。
        l, t = special.EVENT_OPTIONS_AREA[:2]
        return SimpleNamespace(name=name, x=(x - l) * 2, y=(y - t) * 2, width=w * 2, height=h * 2)

    def test_generic_npc_dialogue_advances(self):
        action = special.phone_dialogue(self.frame, self.task, (3, 12))
        self.assertEqual(action, ('事件对白·推进(旅馆的女仆)', special.EVENT_DIALOGUE_ADVANCE))

    def test_ornament_does_not_make_a_second_option(self):
        self.task.ocr = lambda **kwargs: [
            self._word('为', 1300, 480, 32),
            self._word('什么', 1340, 480, 60),
            self._word('C', 1345, 852, 24, 20),
        ]
        self.assertEqual(special._read_event_options(self.frame, self.task), [('为什么', (1343, 500))])
        self.assertEqual(special.phone_dialogue(self.frame, self.task, (3, 12)),
                         ('事件对白·推进(旅馆的女仆)', special.EVENT_DIALOGUE_ADVANCE))

    def test_player_line_advances_only_after_the_event_has_begun(self):
        """选完以后玩家自己会说一句，说话人是玩家的名字。"""
        self.labels[special.EVENT_DIALOGUE_SPEAKER] = ('某位侦探',)
        self.labels[special.EVENT_DIALOGUE_LINE] = ('真希望这不是一块破布，而是一堵厚墙！',)
        self.assertIsNone(special.phone_dialogue(self.frame, self.task, (3, 12)))
        self.assertEqual(special.phone_dialogue(self.frame, self.task, (3, 12), begun=True),
                         ('事件对白·推进(某位侦探)', special.EVENT_DIALOGUE_ADVANCE))
        self.labels[special.EVENT_DIALOGUE_LINE] = ('是否消耗60精力领取激励？',)
        self.assertIsNone(special.phone_dialogue(self.frame, self.task, (3, 12), begun=True))

    def test_dialogue_is_taken_up_half_way_without_knowing_the_room(self):
        """对白进行到一半时启动：左上角是「进度」和房号才推进，别处的对话不碰。"""
        advance = '事件对白·推进(旅馆的女仆)', special.EVENT_DIALOGUE_ADVANCE
        for counter, action in ((('进度', '3/12'), advance), (('进度', '3', '/12'), advance), (('进度',), None), (('3/12',), None), ((), None),
                                (('进度', '0/6'), None)):
            with self.subTest(counter):
                self.labels[36, 88, 213, 185] = counter
                self.assertEqual(special.phone_dialogue(self.frame, self.task, None, begun=True), action)

    def test_uninvited_guest_accepts_live_speaker_and_two_keywords(self):
        self.labels[special.EVENT_DIALOGUE_SPEAKER] = ('旅馆安保',)
        self.labels[special.EVENT_DIALOGUE_LINE] = (
            '我们正在寻找一名欠下巨额住宿费后四处逃窜的住客，他极有可能就躲在您的房间里。请您一会儿开门配合调查。',
        )
        action = special.phone_dialogue(self.frame, self.task, (3, 12))
        self.assertEqual(action, ('事件对白·推进(旅馆安保)', special.EVENT_DIALOGUE_ADVANCE))
        ev = evs.match_event((), speaker='陌生称呼', line=self.labels[special.EVENT_DIALOGUE_LINE][0])
        self.assertIsNotNone(ev)
        self.assertEqual(ev.event_id, 'hotel-event-106')
        choice = evs.choose_event_option(('配合调查', '拒绝开门'), speaker='旅馆安保')
        self.assertEqual(choice.matched_option, '拒绝开门')

    def test_generic_options_pick_best_and_log_reason(self):
        self.task.ocr.return_value = [
            self._word('我偏要回头！', 1300, 480),
            self._word('为什么', 1300, 560),
            self._word('不要回头。', 1300, 640),
        ]
        action = special.phone_dialogue(self.frame, self.task, (3, 12))
        self.assertIsNotNone(action)
        self.assertEqual(action[0], '事件选项·不要回头。')
        self.assertEqual(action[1], (1400, 660))
        self.task.info_set.assert_called_once()
        key, val = self.task.info_set.call_args.args
        self.assertEqual(key, '旅馆事件策略')
        self.assertIn('不要回头。', val)

    def test_safety_boundary_blocks_shop_modal_and_spend_lines(self):
        # 弹窗存在时拒绝推进或选择。
        self.labels[special.MODAL_TITLE] = ('住宿激励',)
        self.assertIsNone(special.phone_dialogue(self.frame, self.task, (3, 12)))
        del self.labels[special.MODAL_TITLE]

        # 商店标题拒绝推进或选择。
        self.labels[special.ROOM_TITLE] = ('补给商店',)
        self.assertIsNone(special.phone_dialogue(self.frame, self.task, (3, 12)))
        del self.labels[special.ROOM_TITLE]

        # 含扣费/消耗词的台词拒绝推进。
        self.labels[special.EVENT_DIALOGUE_LINE] = ('是否消耗60精力领取激励？',)
        self.assertIsNone(special.phone_dialogue(self.frame, self.task, (3, 12)))

        # 死神保险叙事含“购买”但属于已知事件，应允许推进并避开付费选项。
        self.labels[special.EVENT_DIALOGUE_SPEAKER] = ('保险推销员',)
        self.labels[special.EVENT_DIALOGUE_LINE] = ('请问您最近有考虑购买人身意外险吗？',)
        self.task.ocr.return_value = [
            self._word('尊享保险', 1300, 480),
            self._word('基础保险', 1300, 560),
            self._word('哈哈哈，我不买', 1300, 640),
        ]
        action = special.phone_dialogue(self.frame, self.task, (3, 12))
        self.assertEqual(action[0], '事件选项·哈哈哈,我不买')

    def test_unknown_unmatched_options_refuse_blind_click(self):
        self.labels[special.EVENT_DIALOGUE_SPEAKER] = ('陌生弹窗',)
        self.labels[special.EVENT_DIALOGUE_LINE] = ('请选择操作',)
        self.task.ocr.return_value = [
            self._word('甲乙丙', 1300, 480),
            self._word('丁戊己', 1300, 560),
        ]
        self.assertIsNone(special.phone_dialogue(self.frame, self.task, (3, 12)))

    def test_hell_chef_keeps_compatibility_and_records_strategy(self):
        self.labels.update({
            special.EVENT_DIALOGUE_SPEAKER: ('地狱厨神',),
            special.EVENT_DIALOGUE_LINE: ('食肉者狂欢和减脂沙拉，您的选择是？',),
            (1000, 400, 1820, 878): ('食肉者狂欢', '减脂沙拉'),
            (1280, 488, 1710, 554): ('食肉者狂欢',),
            (1280, 555, 1710, 630): ('减脂沙拉',),
        })
        action = special.phone_dialogue(self.frame, self.task, (3, 12))
        self.assertEqual(action, ('电话对白·食肉者狂欢', (1430, 521)))
        self.task.info_set.assert_called_once()
        self.assertEqual(self.task.info_set.call_args.args[0], '旅馆事件策略')


if __name__ == '__main__':
    unittest.main()
