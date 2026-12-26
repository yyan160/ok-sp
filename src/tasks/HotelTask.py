"""希尔伯特旅馆独立实验入口。"""
from time import monotonic

from src import task_settings
from src.daily_flow import stop_outcome
from src.tasks.CombatTask import TIMEOUT, CombatTask
from src.daily_flow.modules import combat, hotel_difficulty, hotel_fight, hotel_roster, hotel_strategy, hotel_policy, hotel_special
from src.daily_flow.modules.hotel import run_hotel
from src.daily_flow.modules.hotel_free import CFG_FREE
from src.daily_flow.modules.hotel_progress import HotelRound

CFG_RUN_COUNT = '刷取次数'


class HotelTask(CombatTask):
    evidence = (('旅馆停止前证据', '停止前证据'), ('旅馆重试', '旅馆重试'), *CombatTask.evidence)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '希尔伯特旅馆（实验）'
        self.description = '实验功能。从大世界任何地方开始，支持循环刷取、四层速刷与可选宝箱领奖。按住 F10 停止。'
        self.instructions = ('实验功能，宝箱领奖与四层速刷默认关闭。在大世界任何地方都能启动，停在别的页面会先退出来；请别停在选人页启动，避免登记到错误难度。'
                             '「旅馆自动选人」默认关闭，开启后所选难度还没配队时自动选：主控灰姑娘，再配击破、生存、辅助各一名，先看练度再看优先级；配过的队伍不改。'
                             '按设置选择层级和难度，优先走战斗门，并按主控与流派智能选择催化剂、'
                             '礼宾卡、随机事件和免费纪念品。补给房里先回血，再用本局的入住招待券买东西，认不准或买不起就直接去下一间。'
                             '识别到退房结算页后退出，不重新挑战。'
                             '走不进下一扇门时停手等 3 分钟，手动走进去再松开键盘鼠标，就自动接着打。'
                             '窗口失焦、遮挡、手动操作或按住 F10 时停止并松开按键。')
        for option in (combat.SINGLE, combat.FINISH, combat.OPTIONAL['dodge'], '大招 Q', '技能 E'):
            self.default_config.pop(option, None)
        hotel_difficulty.configure(self)
        hotel_roster.configure(self)
        hotel_policy.configure(self)
        self.default_config[CFG_RUN_COUNT] = 1
        self.default_config[CFG_FREE] = True
        self.config_type[CFG_RUN_COUNT] = {'min': 1, 'max': 99}
        self.default_config[hotel_special.CFG_CLAIM_REWARD] = False
        self.default_config[hotel_special.CFG_REWARD_MULT] = hotel_special.REWARD_MULT_SINGLE
        self.config_type[hotel_special.CFG_REWARD_MULT] = {
            'type': 'drop_down',
            'options': list(hotel_special.REWARD_MULT_OPTIONS),
        }
        self.default_config[hotel_special.CFG_FOUR_FLOOR] = False
        # 旅馆沿用专用的闪避开关和识别适配；普攻、格挡、闪避默认开启，开场锁敌默认关闭。
        self.default_config[hotel_fight.DODGE] = True
        self.default_config[hotel_strategy.CFG_SMART_CARDS] = True
        self.default_config[combat.OPTIONAL['parry']] = True
        self.default_config['总超时（秒）'] = 1800
        self.config_type['总超时（秒）'] = {'min': 60, 'max': 5400}
        self._hotel_deadline = None
        self.arrange_settings()

    def arrange_settings(self):
        descriptions = getattr(self, 'config_description', {})
        moved = {key: descriptions[key] for key in (
            hotel_roster.CFG_LINEUP, hotel_roster.CFG_AUTO_REGISTER, hotel_policy.TRACK, hotel_policy.WISHLIST)
            if key in descriptions}
        task_settings.arrange(
            self, [hotel_difficulty.LEVEL, hotel_difficulty.MODE, hotel_roster.CFG_AUTO_ROSTER, hotel_policy.MODE],
            [CFG_RUN_COUNT, CFG_FREE, hotel_special.CFG_CLAIM_REWARD, hotel_special.CFG_REWARD_MULT,
             hotel_special.CFG_FOUR_FLOOR,
             hotel_roster.CFG_LINEUP, hotel_roster.CFG_ELEMENT, hotel_roster.CFG_STYLE,
             hotel_roster.CFG_AUTO_REGISTER, hotel_strategy.CFG_SMART_CARDS, hotel_policy.TRACK,
             hotel_policy.WISHLIST, combat.ATTACK, combat.LOCK_ONCE, combat.OPTIONAL['parry'],
             hotel_fight.DODGE, TIMEOUT],
            descriptions={
                **combat.DESCRIPTIONS,
                hotel_roster.CFG_AUTO_ROSTER: '默认关闭。没配过队时自动选：主控灰姑娘，队友看练度和优先级。',
                hotel_policy.MODE: '牌名不全或不在现行表时选中间。',
                CFG_FREE: '最后一轮退房后领每周报酬和积分兑换，不动会员特权。',
                CFG_RUN_COUNT: '连续刷取次数（1~99），1 只刷一轮；中途停机则终止。',
                hotel_special.CFG_CLAIM_REWARD: '开启后按领奖倍率领取 5/12、12/12 宝箱（消耗精力）。',
                hotel_special.CFG_REWARD_MULT: '自动领奖倍率：单倍 60 精力，双倍 120 精力。',
                hotel_special.CFG_FOUR_FLOOR: '开启后在第四层精英房（5/12）自动结束本局。',
                hotel_roster.CFG_LINEUP: '按 1~4 号位填写角色名，留空则自动选人。',
                hotel_roster.CFG_AUTO_REGISTER: '关闭后选完人停在「选择角色」页。',
                hotel_policy.TRACK: '输出优先时按此流派匹配。',
                hotel_policy.WISHLIST: '逗号分隔，优先于流派和通用策略。',
                hotel_fight.DODGE: '核对战斗中的中央 Shift 和闪避提示。',
            },
            tips={
                **combat.TIPS, **moved,
                hotel_difficulty.LEVEL: '停在某个层级的登记页或房间里启动时，就打那个层级。',
                hotel_difficulty.MODE: '最高-X 最低降到难度 I。',
                CFG_RUN_COUNT: '打赢、按设置处理完宝箱并确认退出后，才算一轮并开始下一局；否则停在本局。',
                hotel_special.CFG_CLAIM_REWARD: '开启后在 5/12 与 12/12 自动靠近紫色宝箱「住宿激励」按 F 并按「领奖倍率」领取（消耗精力）；关闭时 5/12 仅借紫箱定位后跳过、12/12 直接找退房离店门。',
                hotel_special.CFG_REWARD_MULT: '开启自动领取宝箱奖励时生效：单倍领取消耗 60 精力，双倍领取消耗 120 精力。',
                hotel_special.CFG_FOUR_FLOOR: '开启后在第四层打完精英房（5/12）自动结束：开了领奖则领完再退，没开直接退出。',
                hotel_fight.DODGE: combat.TIPS[combat.OPTIONAL['dodge']],
            })

    def describe(self, outcome, info, run):
        return stop_outcome.hotel_result(self.name, outcome, info, run)

    def run(self):
        # WGC 可能在任务排队期间换过交互实例，首次输入前重新标记绑定。
        self.executor.interaction.on_run()
        return super().run()

    def check_exit_policy(self):
        super().check_exit_policy()
        if self._hotel_deadline is not None and monotonic() >= self._hotel_deadline:
            raise RuntimeError('旅馆任务达到总超时')

    def task_journal(self, journal):
        return journal.for_module('hotel') if self.config.get(hotel_special.CFG_CLAIM_REWARD) is True else journal

    def run_flow(self, native, lease, journal):
        total = max(1, min(99, int(self.config.get(CFG_RUN_COUNT, 1) or 1)))
        timeout = int(self.config['总超时（秒）'])
        last_result = ''
        completed = 0
        try:
            for idx in range(1, total + 1):
                self._hotel_deadline = monotonic() + timeout
                self.info_set('旅馆轮次', f'{idx}/{total}')
                receipt = HotelRound(collect_free=idx == total and self.config.get(CFG_FREE, True) is True)
                last_result = run_hotel(self, native, lease, journal, receipt)
                if not receipt.complete:  # 没打赢、没按设置领完或没确认退出，都停在本局，不开下一轮
                    return last_result if total == 1 else f'第 {idx}/{total} 轮中止：{last_result}'
                completed += 1
                if idx < total:
                    self.sleep(2.5)
            return last_result if total == 1 else f'已完成 {completed}/{total} 轮旅馆（末轮：{last_result}）。'
        finally:
            self._hotel_deadline = None
