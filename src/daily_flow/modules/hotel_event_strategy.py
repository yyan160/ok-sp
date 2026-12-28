"""希尔伯特旅馆随机事件打分与通用选项选择器（40 事件 / 96 选项）。

覆盖希尔伯特旅馆 25 个通用随机事件及辉煌岁月 5 / 窃语与秘辛 5 / 摩登时代 5，
共 40 个事件 / 96 个选项的静态规则与策略打分。

核心原则：
1. 严格规避纯负面、高风险惩罚（「有代价」「可能失败」且存在安全选项）和「无收获」选项。
2. 商店消费类选项（纪念品代金券 / 古董 / 矿石 / 盲盒付费档）降权，优先无消费或免费礼宾卡/招待券。
3. 当同事件全部选项都带代价或触发战斗时，选择期望最高、语义最安全的选项（若战斗奖励相同则结合队伍生存/强度偏好微调）。
4. 保留既有兼容性：`地狱厨神` 默认偏好 `食肉者狂欢`（无队伍信息时亦如此）。
"""
from __future__ import annotations

from dataclasses import dataclass
import difflib
import re
from typing import Iterable
from unicodedata import normalize

_CLEAN_RE = re.compile(r'[^\u4e00-\u9fffA-Za-z0-9]+')
_TRAD_SINGLE = str.maketrans({
    '減': '减', '說': '说', '話': '话', '問': '问', '給': '给', '買': '买',
    '賣': '卖', '錢': '钱', '書': '书', '館': '馆', '門': '门', '風': '风',
    '雲': '云', '電': '电', '開': '开', '關': '关', '點': '点', '選': '选',
    '項': '项', '體': '体', '驗': '验', '禮': '礼', '賓': '宾', '紀': '纪',
    '費': '费', '無': '无', '與': '与', '為': '为', '過': '过', '進': '进',
    '還': '还', '這': '这', '個': '个', '們': '们', '來': '来', '實': '实',
    '際': '际', '長': '长', '暫': '暂', '貴': '贵', '舊': '旧', '鎖': '锁',
    '紙': '纸', '寫': '写', '詩': '诗', '學': '学', '醫': '医', '險': '险',
    '債': '债', '數': '数', '賭': '赌', '戰': '战', '鬥': '斗', '護': '护',
    '鐵': '铁', '衛': '卫', '歲': '岁', '時': '时', '間': '间', '廳': '厅',
    '樓': '楼', '層': '层', '髮': '发', '聲': '声', '聽': '听', '響': '响',
    '覺': '觉', '觀': '观', '謎': '谜', '圖': '图', '獎': '奖', '勵': '励',
    '謝': '谢', '賠': '赔', '貨': '货', '幣': '币', '寶': '宝', '遺': '遗',
    '墮': '堕', '壞': '坏', '傷': '伤', '懼': '惧', '嚇': '吓', '殺': '杀',
    '屍': '尸', '鈴': '铃', '錯': '错', '誤': '误', '棄': '弃', '離': '离',
    '獨': '独', '難': '难', '簡': '简', '單': '单', '應': '应', '對': '对',
    '誰': '谁', '麼': '么', '嗎': '吗', '裏': '里', '裡': '里', '後': '后',
    '頭': '头', '臉': '脸', '腳': '脚', '腦': '脑', '轉': '转', '續': '续',
    '掛': '挂', '斷': '断', '撥': '拨', '號': '号', '尋': '寻', '鋪': '铺',
    '蓮': '莲', '燈': '灯', '藝': '艺', '術': '术', '適': '适', '臟': '脏',
    '噁': '恶', '嗆': '呛', '嘔': '呕', '樂': '乐', '歡': '欢', '愛': '爱',
    '懷': '怀', '煩': '烦', '鬱': '郁', '窮': '穷', '僱': '雇', '員': '员',
    '僕': '仆', '師': '师', '廚': '厨', '祕': '秘', '競': '竞', '賽': '赛',
    '題': '题', '編': '编', '輯': '辑', '遊': '游', '覽': '览', '礦': '矿',
    '顆': '颗', '貿': '贸', '劃': '划', '專': '专', '屬': '属', '擁': '拥',
    '強': '强', '軟': '软', '滿': '满', '當': '当', '別': '别', '麗': '丽',
    '偉': '伟', '毀': '毁', '滅': '灭', '銷': '销', '廠': '厂', '縮': '缩',
    '撫': '抚', '興': '兴', '試': '试', '務': '务', '動': '动', '碼': '码',
    '鄰': '邻', '國': '国', '邁': '迈', '紳': '绅', '產': '产', '槽': '槽',
    '現': '现', '狀': '状', '軍': '军', '槍': '枪', '爭': '争', '論': '论',
    '遠': '远', '熱': '热', '幾': '几',
})


def normalize_event_text(text: str | None) -> str:
    """将 OCR/资料文本规范为简体字母数字中文串，便于稳定匹配事件与选项。"""
    if not text:
        return ''
    s = normalize('NFKC', str(text)).translate(_TRAD_SINGLE)
    return _CLEAN_RE.sub('', s)


@dataclass(frozen=True)
class EventOptionInfo:
    event_id: str
    event_title: str
    scope: str                       # 三主题通用 | 辉煌岁月 | 窃语与秘辛 | 摩登时代
    option: str
    marks: tuple[str, ...]           # 有代价 | 可能失败 | 无收获 | 触发战斗
    advice: str                      # 推荐 | 可选 | 不推荐
    base_score: float                # 基础静态分（正=优选，负=规避）
    reward_kind: str                 # gift | card | ticket | insight | combat | safe | cost | gamble | none
    reason: str
    spend_risk: bool = False         # 是否暗示商店花钱/先付钱
    preference_tags: tuple[str, ...] = ()  # 可与队伍/策略偏好耦合的轻量标签


@dataclass(frozen=True)
class EventInfo:
    event_id: str
    title: str
    scope: str
    speakers: tuple[str, ...]        # 可能出现在对话框左侧的说话人名称
    keywords: tuple[str, ...]        # 进场台词/标题关键词，用于无说话人或同名 NPC 消歧
    flags: tuple[str, ...]
    options: tuple[EventOptionInfo, ...]


@dataclass(frozen=True)
class EventChoice:
    index: int
    event_id: str | None
    event_title: str | None
    matched_option: str | None
    scores: tuple[float, ...]
    used_strategy: bool
    reason: str


def _opt(
    event_id: str,
    title: str,
    scope: str,
    option: str,
    marks: tuple[str, ...],
    advice: str,
    base_score: float,
    reward_kind: str,
    reason: str,
    *,
    spend_risk: bool = False,
    preference_tags: tuple[str, ...] = (),
) -> EventOptionInfo:
    return EventOptionInfo(
        event_id=event_id,
        event_title=title,
        scope=scope,
        option=option,
        marks=marks,
        advice=advice,
        base_score=base_score,
        reward_kind=reward_kind,
        reason=reason,
        spend_risk=spend_risk,
        preference_tags=preference_tags,
    )


def _ev(
    event_id: str,
    title: str,
    scope: str,
    speakers: tuple[str, ...],
    keywords: tuple[str, ...],
    flags: tuple[str, ...],
    options: tuple[EventOptionInfo, ...],
) -> EventInfo:
    return EventInfo(
        event_id=event_id,
        title=title,
        scope=scope,
        speakers=speakers,
        keywords=keywords,
        flags=flags,
        options=options,
    )


# 全量 40 个随机事件 / 96 个选项（三主题通用 25 + 辉煌岁月 5 + 窃语与秘辛 5 + 摩登时代 5）
EVENTS: tuple[EventInfo, ...] = (
    # ==================== 三主题通用（25 个 / 63 选项） ====================
    _ev('hotel-event-101', '天籁之音', '三主题通用', ('奇妙的律动',),
        ('3-3-3', '旋律', '律动', '音节', '交响乐'), (), (
            _opt('hotel-event-101', '天籁之音', '三主题通用', '现实巧合', (), '可选',
                 22.0, 'insight', '无代价无失败，叙事完整（三项无明确收益差）'),
            _opt('hotel-event-101', '天籁之音', '三主题通用', '实验音乐', (), '可选',
                 21.0, 'insight', '无代价无失败，偏向感悟描写（三项无明确收益差）'),
            _opt('hotel-event-101', '天籁之音', '三主题通用', '摩斯密码', (), '可选',
                 20.0, 'safe', '无代价无失败，仅放下电话无奖励字样'),
        )),
    _ev('hotel-event-102', '地狱厨神', '三主题通用', ('地狱厨神',),
        ('地狱厨神', '食肉者狂欢', '减脂沙拉', '厨师长', '两种套餐'), (), (
            _opt('hotel-event-102', '地狱厨神', '三主题通用', '食肉者狂欢', (), '可选',
                 26.0, 'insight', '无代价无失败，解开谜团并保持既有默认选择',
                 preference_tags=('输出', '高频', '直伤')),
            _opt('hotel-event-102', '地狱厨神', '三主题通用', '减脂沙拉', (), '可选',
                 24.0, 'insight', '无代价无失败，思维冷峻敏锐（两项无数值差）',
                 preference_tags=('生存', '治疗')),
        )),
    _ev('hotel-event-103', '爱的告白', '三主题通用', ('陷入爱河之人',),
        ('我的灵魂', '我的月亮', '告白', '玫瑰', '求爱者'), (), (
            _opt('hotel-event-103', '爱的告白', '三主题通用', '呼叫旅馆前台', (), '推荐',
                 82.0, 'gift', '推荐：明确奉上薄礼且无代价标签'),
            _opt('hotel-event-103', '爱的告白', '三主题通用', '你的爱人在隔壁', (), '不推荐',
                 -20.0, 'none', '不推荐：无奖励描写，仅对方哭泣'),
        )),
    _ev('hotel-event-104', '失物招领', '三主题通用', ('行李寄存处',),
        ('行李寄存处', '被盗的行李', '华贵行李箱', '破旧行李箱'), (), (
            _opt('hotel-event-104', '失物招领', '三主题通用', '破旧行李箱', (), '推荐',
                 80.0, 'gift', '推荐：最珍贵的是箱子本身，明确有收获'),
            _opt('hotel-event-104', '失物招领', '三主题通用', '华贵行李箱', (), '不推荐',
                 -18.0, 'none', '不推荐：珠宝非己物，疑似空手而归'),
        )),
    _ev('hotel-event-105', '花香满屋', '三主题通用', ('黛芬女士',),
        ('黛芬女士', '花房', '窗台上的那束花', '玫瑰和月季'), ('有代价',), (
            _opt('hotel-event-105', '花香满屋', '三主题通用', '委婉拒绝', (), '推荐',
                 85.0, 'gift', '推荐：无代价标签且仍获赠礼物'),
            _opt('hotel-event-105', '花香满屋', '三主题通用', '玫瑰', ('有代价',), '不推荐',
                 -65.0, 'cost', '不推荐：有代价标签，被刺扎伤'),
            _opt('hotel-event-105', '花香满屋', '三主题通用', '月季', ('有代价',), '不推荐',
                 -68.0, 'cost', '不推荐：有代价标签，士气受打击'),
        )),
    _ev('hotel-event-106', '不速之客', '三主题通用', ('旅馆安保', '旅馆保全'),
        ('旅馆安保', '旅馆保全', '欠下巨额住宿费', '躲在您的房间'), ('有代价',), (
            _opt('hotel-event-106', '不速之客', '三主题通用', '拒绝开门', (), '推荐',
                 84.0, 'gift', '推荐：无代价标签，获得黑影留下的谢礼'),
            _opt('hotel-event-106', '不速之客', '三主题通用', '配合调查', ('有代价',), '不推荐',
                 -70.0, 'cost', '不推荐：有代价标签，扭打受伤'),
        )),
    _ev('hotel-event-107', '睡眠体验', '三主题通用', ('首席睡眠体验官',),
        ('首席睡眠体验官', '寝具', '梦境借给我们'), (), (
            _opt('hotel-event-107', '睡眠体验', '三主题通用', '软床', (), '推荐',
                 82.0, 'gift', '推荐：枕边多出几件精致小东西，无代价'),
            _opt('hotel-event-107', '睡眠体验', '三主题通用', '婉言谢绝', (), '推荐',
                 80.0, 'gift', '推荐：明确获得小小补偿，无风险'),
            _opt('hotel-event-107', '睡眠体验', '三主题通用', '硬床', (), '可选',
                 28.0, 'insight', '可选：仅写迸发灵感，奖励不明确'),
        )),
    _ev('hotel-event-108', '唯有满意', '三主题通用', ('旅馆前台', '前台服务人员'),
        ('满意度调查', '满意', '相当满意', '特别满意'), ('可能失败',), (
            _opt('hotel-event-108', '唯有满意', '三主题通用', '满意', (), '推荐',
                 86.0, 'gift', '推荐：无可能失败标签，稳获谢礼'),
            _opt('hotel-event-108', '唯有满意', '三主题通用', '相当满意', ('可能失败',), '不推荐',
                 -55.0, 'gamble', '不推荐：可能失败标签'),
            _opt('hotel-event-108', '唯有满意', '三主题通用', '特别满意', ('可能失败',), '不推荐',
                 -58.0, 'gamble', '不推荐：可能失败标签'),
        )),
    _ev('hotel-event-109', '维修艺术', '三主题通用', ('维修部员工',),
        ('维修部', '深蓝色旧制服', '莲蓬头', '吊灯', '床铺'), ('可能失败',), (
            _opt('hotel-event-109', '维修艺术', '三主题通用', '修理床铺', (), '推荐',
                 86.0, 'gift', '推荐：无可能失败标签，从旧被褥钩出小东西'),
            _opt('hotel-event-109', '维修艺术', '三主题通用', '修理莲蓬头', ('可能失败',), '不推荐',
                 -55.0, 'gamble', '不推荐：可能失败标签'),
            _opt('hotel-event-109', '维修艺术', '三主题通用', '修理吊灯', ('可能失败',), '不推荐',
                 -55.0, 'gamble', '不推荐：可能失败标签'),
        )),
    _ev('hotel-event-110', '午夜凶铃', '三主题通用', ('神秘女性',),
        ('电话线早已被切断', '嘻嘻嘻', '我来找你了', '窗帘后', '床底'), ('有代价',), (
            _opt('hotel-event-110', '午夜凶铃', '三主题通用', '躲在窗帘后', ('有代价',), '可选',
                 -30.0, 'cost', '两项均有代价且结果同型（重获新生），相对更整洁安全'),
            _opt('hotel-event-110', '午夜凶铃', '三主题通用', '钻进床底', ('有代价',), '可选',
                 -31.0, 'cost', '两项均有代价且结果同型（重获新生）'),
        )),
    _ev('hotel-event-111', '投资顾问', '三主题通用', ('投资顾问',),
        ('投资顾问', '投资计划', '债券', '指数', '期货'), ('可能失败',), (
            _opt('hotel-event-111', '投资顾问', '三主题通用', '低风险的债券', (), '推荐',
                 88.0, 'gift', '推荐：稳定收益绝不赔本，无可能失败标签'),
            _opt('hotel-event-111', '投资顾问', '三主题通用', '中风险的指数', ('可能失败',), '不推荐',
                 -55.0, 'gamble', '不推荐：可能失败标签'),
            _opt('hotel-event-111', '投资顾问', '三主题通用', '高风险的期货', ('可能失败',), '不推荐',
                 -65.0, 'gamble', '不推荐：可能失败且高杠杆高风险'),
        )),
    _ev('hotel-event-112', '你的名字', '三主题通用', ('陌生的老者',),
        ('陌生的老者', '挂断电话', '继续拨号'), ('可能失败',), (
            _opt('hotel-event-112', '你的名字', '三主题通用', '挂断电话', (), '推荐',
                 82.0, 'insight', '推荐：无可能失败标签，获得全新感悟'),
            _opt('hotel-event-112', '你的名字', '三主题通用', '继续拨号', ('可能失败',), '不推荐',
                 -55.0, 'gamble', '不推荐：可能失败标签'),
        )),
    _ev('hotel-event-113', '走私风云', '三主题通用', ('邻国走私者',),
        ('走私者', '书桌', '浴室', '窗外'), ('无收获',), (
            _opt('hotel-event-113', '走私风云', '三主题通用', '搜寻书桌', (), '推荐',
                 85.0, 'gift', '推荐：摸到沉甸甸的密封金属盒，无摔倒描写'),
            _opt('hotel-event-113', '走私风云', '三主题通用', '翻找浴室', (), '推荐',
                 83.0, 'gift', '推荐：浴缸底部发现防水布包裹，有奖励'),
            _opt('hotel-event-113', '走私风云', '三主题通用', '看看窗外', ('无收获',), '不推荐',
                 -80.0, 'none', '不推荐：明确无收获标签，一无所获'),
        )),
    _ev('hotel-event-114', '知识竞赛', '三主题通用', ('主持人',),
        ('知识竞赛', '主持人', '参与竞答', '反向竞答', '题库'), (), (
            _opt('hotel-event-114', '知识竞赛', '三主题通用', '反向竞答', (), '推荐',
                 85.0, 'gift', '推荐：清空奖池并送来成堆奖品'),
            _opt('hotel-event-114', '知识竞赛', '三主题通用', '参与竞答', (), '推荐',
                 83.0, 'gift', '推荐：答空题库并获成堆奖品'),
        )),
    _ev('hotel-event-115', '一代文豪', '三主题通用', ('绝望的编辑',),
        ('绝望的编辑', '撰写诗集', '撰写小说', '旅游指南'), (), (
            _opt('hotel-event-115', '一代文豪', '三主题通用', '撰写小说', (), '推荐',
                 84.0, 'gift', '推荐：双城记完售，无失败标签'),
            _opt('hotel-event-115', '一代文豪', '三主题通用', '撰写诗集', (), '推荐',
                 83.0, 'gift', '推荐：受上流社会追捧，无失败标签'),
            _opt('hotel-event-115', '一代文豪', '三主题通用', '旅游指南', (), '推荐',
                 82.0, 'gift', '推荐：旅行圣经人手一册，无失败标签'),
        )),
    _ev('hotel-event-116', '死神保险', '三主题通用', ('保险推销员',),
        ('死神保险', '意外险', '获赔率', '基础保险', '尊享保险'), ('有代价',), (
            _opt('hotel-event-116', '死神保险', '三主题通用', '哈哈哈，我不买', (), '推荐',
                 90.0, 'safe', '推荐：不花钱不出意外，完全安全'),
            _opt('hotel-event-116', '死神保险', '三主题通用', '基础保险', ('有代价',), '不推荐',
                 -72.0, 'cost', '不推荐：有代价标签，花钱且扭伤脚踝', spend_risk=True),
            _opt('hotel-event-116', '死神保险', '三主题通用', '尊享保险', ('有代价',), '不推荐',
                 -90.0, 'cost', '不推荐：有代价标签，高额消费且几乎丢半条命', spend_risk=True),
        )),
    _ev('hotel-event-117', '坏水果', '三主题通用', ('旅馆服务员',),
        ('水果', '坏了', '告知服务员', '闭口不提', '疏漏'), ('有代价',), (
            _opt('hotel-event-117', '坏水果', '三主题通用', '告知服务员', (), '推荐',
                 86.0, 'gift', '推荐：换新鲜水果并减免入住费，无代价'),
            _opt('hotel-event-117', '坏水果', '三主题通用', '闭口不提', ('有代价',), '不推荐',
                 -70.0, 'cost', '不推荐：有代价标签，吃出肠胃炎'),
        )),
    _ev('hotel-event-118', '顾客优惠', '三主题通用', ('旅馆服务员',),
        ('优惠活动', '费用减免', '高额礼宾卡', '商品代金券', '纪念品代金券'), ('有代价',), (
            _opt('hotel-event-118', '顾客优惠', '三主题通用', '礼宾卡', (), '推荐',
                 92.0, 'card', '推荐：免费获取礼宾卡直接提升战力',
                 preference_tags=('输出', '高频', '生存')),
            _opt('hotel-event-118', '顾客优惠', '三主题通用', '费用减免', (), '推荐',
                 88.0, 'ticket', '推荐：获取入住招待券（可喂挥金如土且无购物风险）'),
            _opt('hotel-event-118', '顾客优惠', '三主题通用', '纪念品代金券', ('有代价',), '可选',
                 -45.0, 'cost', '需进商店消费，自动化脚本不购物，降权规避', spend_risk=True),
        )),
    _ev('hotel-event-119', '数量与品质', '三主题通用', ('狂热的赌徒',),
        ('狂热的赌徒', '多个玩法', '多多益善', '有把握的最好'), ('触发战斗',), (
            _opt('hotel-event-119', '数量与品质', '三主题通用', '多多益善', ('触发战斗',), '可选',
                 -15.0, 'combat', '两项均触发战斗且未写奖励差，偏高频数量',
                 preference_tags=('高频', '输出')),
            _opt('hotel-event-119', '数量与品质', '三主题通用', '有把握的最好', ('触发战斗',), '可选',
                 -16.0, 'combat', '两项均触发战斗且未写奖励差，偏稳健品质',
                 preference_tags=('低频', '破韧', '生存')),
        )),
    _ev('hotel-event-120', '神秘的女人', '三主题通用', ('神秘的女声',),
        ('神秘的女声', '短暂却快乐', '不定却长久', '永别了'), (), (
            _opt('hotel-event-120', '神秘的女人', '三主题通用', '不定却长久', (), '推荐',
                 80.0, 'gift', '推荐：收到一份礼物（两项结果同型）'),
            _opt('hotel-event-120', '神秘的女人', '三主题通用', '短暂却快乐', (), '推荐',
                 79.0, 'gift', '推荐：收到一份礼物（两项结果同型）'),
        )),
    _ev('hotel-event-121', '秘密交易', '三主题通用', ('鬼鬼祟祟的声音',),
        ('鬼鬼祟祟', '再做笔生意', '古董', '矿石', '你找错人了'), ('有代价', '无收获'), (
            _opt('hotel-event-121', '秘密交易', '三主题通用', '你找错人了', ('无收获',), '不推荐',
                 -10.0, 'none', '无收获但零花钱零风险，优于先付钱的未知交易'),
            _opt('hotel-event-121', '秘密交易', '三主题通用', '古董', ('有代价',), '可选',
                 -55.0, 'cost', '需先付钱再收匿名包裹，收益不明且脚本不购物', spend_risk=True),
            _opt('hotel-event-121', '秘密交易', '三主题通用', '矿石', ('有代价',), '可选',
                 -56.0, 'cost', '需先付钱再收匿名包裹，收益不明且脚本不购物', spend_risk=True),
        )),
    _ev('hotel-event-122', '错误的房间', '三主题通用', ('旅馆经理',),
        ('旅馆经理', '新的房间钥匙', '217号', '237号'), (), (
            _opt('hotel-event-122', '错误的房间', '三主题通用', '217号', (), '推荐',
                 84.0, 'gift', '推荐：新钥匙 + 表达歉意的纪念品'),
            _opt('hotel-event-122', '错误的房间', '三主题通用', '237号', (), '可选',
                 38.0, 'gift', '可选：无237号房，仅得小礼物一份'),
        )),
    _ev('hotel-event-123', '硬币的去向', '三主题通用', ('神秘商客',),
        ('神秘商客', '硬币', '简单的就好', '有点挑战性', '最高难度'), ('可能失败',), (
            _opt('hotel-event-123', '硬币的去向', '三主题通用', '简单的就好', (), '推荐',
                 88.0, 'gift', '推荐：无可能失败标签，轻松赢下赌局'),
            _opt('hotel-event-123', '硬币的去向', '三主题通用', '有点挑战性', ('可能失败',), '不推荐',
                 -55.0, 'gamble', '不推荐：可能失败标签'),
            _opt('hotel-event-123', '硬币的去向', '三主题通用', '最高难度', ('可能失败',), '不推荐',
                 -62.0, 'gamble', '不推荐：可能失败且难度最高风险大'),
        )),
    _ev('hotel-event-124', '盲盒', '三主题通用', ('礼品商店服务员',),
        ('礼品商店', '盲盒', '木桩', '正常购物', '贵有贵的道理'), ('可能失败',), (
            _opt('hotel-event-124', '盲盒', '三主题通用', '正常购物就可以了', (), '可选',
                 30.0, 'safe', '无可能失败标签，风险低于盲盒赌博', spend_risk=True),
            _opt('hotel-event-124', '盲盒', '三主题通用', '便宜的没中也不亏', ('可能失败',), '不推荐',
                 -58.0, 'gamble', '不推荐：可能失败标签', spend_risk=True),
            _opt('hotel-event-124', '盲盒', '三主题通用', '贵有贵的道理', ('可能失败',), '不推荐',
                 -75.0, 'gamble', '不推荐：可能失败且高额消费', spend_risk=True),
        )),
    _ev('hotel-event-125', '说客的好处', '三主题通用', ('犹豫不决的富豪',),
        ('犹豫不决的富豪', '罗杰', '戴文', '自动化工厂', '马车'), (), (
            _opt('hotel-event-125', '说客的好处', '三主题通用', '戴文', (), '推荐',
                 82.0, 'gift', '推荐：如约送来酬谢（两项收益同型）'),
            _opt('hotel-event-125', '说客的好处', '三主题通用', '罗杰', (), '推荐',
                 81.0, 'gift', '推荐：送来事成之后的好处（两项收益同型）'),
        )),

    # ==================== 辉煌岁月专属（5 个 / 11 选项） ====================
    _ev('hotel-event-201', '迷路的客人', '辉煌岁月', ('迷路的客人',),
        ('迷路的客人', '无能为力', '建议住下', '出口'), (), (
            _opt('hotel-event-201', '迷路的客人', '辉煌岁月', '无能为力', (), '可选',
                 28.0, 'gift', '无代价，捡起客人遗落之物（两项同型，态度较诚实）'),
            _opt('hotel-event-201', '迷路的客人', '辉煌岁月', '建议住下', (), '可选',
                 27.0, 'gift', '无代价，捡起客人遗落之物（两项同型）'),
        )),
    _ev('hotel-event-202', '回头客', '辉煌岁月', ('回头客',),
        ('回头客', '你走错了', '你没走错'), (), (
            _opt('hotel-event-202', '回头客', '辉煌岁月', '你没走错', (), '推荐',
                 80.0, 'gift', '推荐：获得谢礼（两项同型）'),
            _opt('hotel-event-202', '回头客', '辉煌岁月', '你走错了', (), '推荐',
                 79.0, 'gift', '推荐：获得谢礼（两项同型）'),
        )),
    _ev('hotel-event-203', '暂住客 · 长住客', '辉煌岁月', ('暂住客', '长住客'),
        ('暂住客', '长住客', '确实奇怪', '不奇怪'), ('有代价',), (
            _opt('hotel-event-203', '暂住客 · 长住客', '辉煌岁月', '确实奇怪', (), '推荐',
                 84.0, 'gift', '推荐：无代价，获暂住客转赠之物'),
            _opt('hotel-event-203', '暂住客 · 长住客', '辉煌岁月', '不奇怪', ('有代价',), '不推荐',
                 -65.0, 'cost', '不推荐：有代价标签，眼前眩晕'),
        )),
    _ev('hotel-event-204', '困惑的客人', '辉煌岁月', ('困惑的客人',),
        ('困惑的客人', '你付过钱了', '其他旅馆都这样'), (), (
            _opt('hotel-event-204', '困惑的客人', '辉煌岁月', '你付过钱了', (), '推荐',
                 80.0, 'gift', '推荐：服务人员带来礼物（两项同型）'),
            _opt('hotel-event-204', '困惑的客人', '辉煌岁月', '其他旅馆都这样', (), '推荐',
                 79.0, 'gift', '推荐：服务人员带来礼物（两项同型）'),
        )),
    _ev('hotel-event-205', '旅馆的女仆', '辉煌岁月', ('旅馆的女仆',),
        ('入住旅馆的注意事项', '不要回头', '我偏要回头', '标记你住过的房间'), ('有代价',), (
            _opt('hotel-event-205', '旅馆的女仆', '辉煌岁月', '不要回头。', (), '推荐',
                 90.0, 'gift', '推荐：遵循规则怪谈，女仆呈上旅馆礼物且无代价'),
            _opt('hotel-event-205', '旅馆的女仆', '辉煌岁月', '为什么', ('有代价',), '不推荐',
                 -68.0, 'cost', '不推荐：有代价标签，触怒女仆'),
            _opt('hotel-event-205', '旅馆的女仆', '辉煌岁月', '我偏要回头！', ('有代价',), '不推荐',
                 -80.0, 'cost', '不推荐：有代价标签，明确付出代价'),
        )),

    # ==================== 窃语与秘辛专属（5 个 / 11 选项） ====================
    _ev('hotel-event-206', '铁腕主战派 · 和平主义者', '窃语与秘辛', ('和平主义者', '铁腕主战派'),
        ('支持和平主义者', '支持铁腕主战派', '出海征战', '伊莎贝拉'), (), (
            _opt('hotel-event-206', '铁腕主战派 · 和平主义者', '窃语与秘辛', '支持铁腕主战派', (), '推荐',
                 81.0, 'gift', '推荐：支持追求力量并给增益/物资',
                 preference_tags=('输出', '高频')),
            _opt('hotel-event-206', '铁腕主战派 · 和平主义者', '窃语与秘辛', '支持和平主义者', (), '推荐',
                 80.0, 'gift', '推荐：和平主义者分享物资',
                 preference_tags=('生存', '治疗')),
        )),
    _ev('hotel-event-207', '悲观的老者', '窃语与秘辛', ('悲观的老者',),
        ('悲观的老者', '花家族', '风家族', '远行', '留守'), (), (
            _opt('hotel-event-207', '悲观的老者', '窃语与秘辛', '留守', (), '推荐',
                 82.0, 'gift', '推荐：获世代传承的宝藏'),
            _opt('hotel-event-207', '悲观的老者', '窃语与秘辛', '远行', (), '推荐',
                 80.0, 'gift', '推荐：带着智者的馈赠离开'),
        )),
    _ev('hotel-event-208', '自恃的贵族 · 远虑的贵族', '窃语与秘辛', ('自恃的贵族', '远虑的贵族'),
        ('自恃的贵族', '远虑的贵族', '我赌女王是对的', '我赌女王是错的'), ('有代价',), (
            _opt('hotel-event-208', '自恃的贵族 · 远虑的贵族', '窃语与秘辛', '我赌女王是错的', (), '推荐',
                 85.0, 'gift', '推荐：无代价，贵族赠送工匠作品'),
            _opt('hotel-event-208', '自恃的贵族 · 远虑的贵族', '窃语与秘辛', '我赌女王是对的', ('有代价',), '不推荐',
                 -65.0, 'cost', '不推荐：有代价标签，贵族摔门而去'),
        )),
    _ev('hotel-event-209', '破碎的信件', '窃语与秘辛', ('破碎的信件',),
        ('狼人', '液银实验', '馨西亚', '销毁信件', '保管信件'), ('触发战斗',), (
            _opt('hotel-event-209', '破碎的信件', '窃语与秘辛', '保管信件', ('触发战斗',), '可选',
                 -15.0, 'combat', '两项均触发战斗，保留情报更稳妥'),
            _opt('hotel-event-209', '破碎的信件', '窃语与秘辛', '销毁信件', ('触发战斗',), '可选',
                 -16.0, 'combat', '两项均触发战斗'),
        )),
    _ev('hotel-event-210', '狂热的崇拜者', '窃语与秘辛', ('狂热的崇拜者',),
        ('玛丽女王', '始圣母', '伟大的玛丽女王', '别的女王更伟大', '还是算了'), ('有代价', '无收获'), (
            _opt('hotel-event-210', '狂热的崇拜者', '窃语与秘辛', '还是算了', ('无收获',), '可选',
                 -5.0, 'none', '无收获但安静无事，两害相权最安全'),
            _opt('hotel-event-210', '狂热的崇拜者', '窃语与秘辛', '伟大的玛丽女王', ('有代价',), '不推荐',
                 -65.0, 'cost', '不推荐：有代价标签，狂热呼喊'),
            _opt('hotel-event-210', '狂热的崇拜者', '窃语与秘辛', '别的女王更伟大', ('有代价',), '不推荐',
                 -85.0, 'cost', '不推荐：有代价且敌对警告“马上过去”'),
        )),

    # ==================== 摩登时代专属（5 个 / 11 选项） ====================
    _ev('hotel-event-211', '中产衣着的绅士', '摩登时代', ('中产衣着的绅士',),
        ('中产衣着的绅士', '反应釜普及', '感觉不错', '不太适应'), (), (
            _opt('hotel-event-211', '中产衣着的绅士', '摩登时代', '感觉不错', (), '推荐',
                 81.0, 'gift', '推荐：对方满意并赠送礼物'),
            _opt('hotel-event-211', '中产衣着的绅士', '摩登时代', '不太适应', (), '推荐',
                 80.0, 'gift', '推荐：对方送来物资作为鼓励'),
        )),
    _ev('hotel-event-212', '沉吟的兵刃专家', '摩登时代', ('沉吟的兵刃专家',),
        ('沉吟的兵刃专家', '建议跳槽', '建议保持现状', '安全部'), (), (
            _opt('hotel-event-212', '沉吟的兵刃专家', '摩登时代', '建议保持现状', (), '可选',
                 22.0, 'insight', '纯叙事无代价无奖励差，偏稳妥'),
            _opt('hotel-event-212', '沉吟的兵刃专家', '摩登时代', '建议跳槽', (), '可选',
                 21.0, 'insight', '纯叙事无代价无奖励差'),
        )),
    _ev('hotel-event-213', '畏畏缩缩的工人', '摩登时代', ('畏畏缩缩的工人',),
        ('畏畏缩缩的工人', '安抚工人', '尽快离开', '反应釜就恶心'), ('有代价',), (
            _opt('hotel-event-213', '畏畏缩缩的工人', '摩登时代', '尽快离开', ('有代价',), '不推荐',
                 -38.0, 'cost', '两项均有代价，尽快离开避免进一步刺激冲突'),
            _opt('hotel-event-213', '畏畏缩缩的工人', '摩登时代', '安抚工人', ('有代价',), '不推荐',
                 -42.0, 'cost', '两项均有代价，安抚会刺激工人呕吐'),
        )),
    _ev('hotel-event-214', '豪迈的富商', '摩登时代', ('豪迈的富商',),
        ('豪迈的富商', '那我试试看', '我没兴趣', '剥夺特权'), (), (
            _opt('hotel-event-214', '豪迈的富商', '摩登时代', '那我试试看', (), '推荐',
                 81.0, 'gift', '推荐：可在仓库挑一份礼物'),
            _opt('hotel-event-214', '豪迈的富商', '摩登时代', '我没兴趣', (), '推荐',
                 80.0, 'gift', '推荐：富商坚持让你挑一份礼物'),
        )),
    _ev('hotel-event-215', '神智不清的病人', '摩登时代', ('神智不清的病人',),
        ('神智不清的病人', '虚无的海洋', '蓝洞', '大洞', '挂断', '求助服务人员'), ('有代价',), (
            _opt('hotel-event-215', '神智不清的病人', '摩登时代', '挂断', (), '推荐',
                 86.0, 'safe', '推荐：挂断电话，安全无代价'),
            _opt('hotel-event-215', '神智不清的病人', '摩登时代', '求助服务人员', ('有代价',), '不推荐',
                 -65.0, 'cost', '不推荐：有代价标签'),
            _opt('hotel-event-215', '神智不清的病人', '摩登时代', '追问', ('有代价',), '不推荐',
                 -80.0, 'cost', '不推荐：有代价标签，呼吸一滞疑似受侵蚀'),
        )),
)

# 索引结构（模块导入时构建一次）
EVENTS_BY_ID: dict[str, EventInfo] = {ev.event_id: ev for ev in EVENTS}
OPTIONS_BY_KEY: dict[tuple[str, str], EventOptionInfo] = {}
OPTION_OWNER: dict[str, list[EventOptionInfo]] = {}
ALL_SPEAKERS: frozenset[str] = frozenset(
    normalize_event_text(s) for ev in EVENTS for s in ev.speakers if s
)
ALL_KNOWN_SPEAKERS: tuple[str, ...] = tuple(
    sorted({s for ev in EVENTS for s in ev.speakers if s}, key=len, reverse=True)
)
_EVENTS_BY_SPEAKER: dict[str, list[EventInfo]] = {}

for _ev_item in EVENTS:
    for _sp in _ev_item.speakers:
        _norm_sp = normalize_event_text(_sp)
        if _norm_sp:
            _EVENTS_BY_SPEAKER.setdefault(_norm_sp, []).append(_ev_item)
    for _op in _ev_item.options:
        _norm_op = normalize_event_text(_op.option)
        OPTIONS_BY_KEY[(_ev_item.event_id, _norm_op)] = _op
        OPTION_OWNER.setdefault(_norm_op, []).append(_op)

# 通用安全语义规则（用于 OCR 部分缺字或未命中精确表时的保守兜底）
_AVOID_KEYWORDS = (
    '高风险', '最高难度', '尊享保险', '基础保险', '偏要回头', '追问', '别的女王更伟大',
    '继续拨号', '闭口不提', '配合调查', '纪念品代金券', '看看窗外',
)
_SAFE_KEYWORDS = (
    '拒绝', '谢绝', '挂断', '我不买', '算了', '不要回头', '低风险', '简单', '满意', '离开',
)
_SPEND_WORDS = ('购买', '付费', '支付', '扣除', '花费', '消耗', '先付钱', '买')


def _option_match_score(norm_raw: str, norm_target: str) -> float:
    if not norm_raw or not norm_target:
        return 0.0
    if norm_raw == norm_target:
        return 1.0
    if len(norm_raw) >= 2 and len(norm_target) >= 2:
        if norm_raw in norm_target or norm_target in norm_raw:
            shorter = min(len(norm_raw), len(norm_target))
            longer = max(len(norm_raw), len(norm_target))
            if shorter >= 2 and shorter / longer >= 0.60:
                return 0.88 + 0.10 * (shorter / longer)
    ratio = difflib.SequenceMatcher(None, norm_raw, norm_target).ratio()
    return ratio if ratio >= 0.72 else 0.0


def match_event(
    options: Iterable[str] = (),
    *,
    speaker: str | None = None,
    line: str | None = None,
    title: str | None = None,
) -> EventInfo | None:
    """结合说话人、标题、对白关键词与选项文本集合定位所属事件。"""
    norm_opts = [normalize_event_text(o) for o in options if normalize_event_text(o)]
    norm_sp = normalize_event_text(speaker)
    norm_line = normalize_event_text(line)
    norm_title = normalize_event_text(title)

    best_ev: EventInfo | None = None
    best_score = 0.0
    for ev in EVENTS:
        sc = 0.0
        if norm_title and normalize_event_text(ev.title) == norm_title:
            sc += 50.0
        if norm_sp:
            sp_norms = [normalize_event_text(s) for s in ev.speakers]
            if norm_sp in sp_norms:
                sc += 18.0
            elif any(len(s) >= 2 and (s in norm_sp or norm_sp in s) for s in sp_norms):
                sc += 10.0
        if norm_line:
            for kw in ev.keywords:
                nkw = normalize_event_text(kw)
                if nkw and nkw in norm_line:
                    sc += 4.5
        if norm_opts:
            matched_ops = 0
            sum_sim = 0.0
            used_targets: set[str] = set()
            for no in norm_opts:
                top_sim = 0.0
                top_key = ''
                for op in ev.options:
                    nop = normalize_event_text(op.option)
                    if nop in used_targets:
                        continue
                    sim = _option_match_score(no, nop)
                    if sim > top_sim:
                        top_sim = sim
                        top_key = nop
                if top_sim > 0.0:
                    matched_ops += 1
                    sum_sim += top_sim
                    used_targets.add(top_key)
            if matched_ops:
                sc += sum_sim * 12.0
                if matched_ops == len(norm_opts):
                    sc += 6.0
                if matched_ops == len(ev.options):
                    sc += 6.0
        if sc > best_score:
            best_score = sc
            best_ev = ev
    return best_ev if best_score >= 8.5 else None


def score_event_option(
    option: EventOptionInfo,
    *,
    preferred_tags: Iterable[str] = (),
    team_tags: Iterable[str] = (),
    has_healer: bool = False,
    avoid_combat: bool = False,
    avoid_spend: bool = True,
) -> float:
    """计算单个已知事件选项的综合期望得分。

    基础分已编码 `事件建议96.csv` 的推荐/可选/不推荐结论及收益/代价/可能失败/无收获标签；
    此处再叠加轻量策略偏好（高频/输出/生存/治疗）与脚本边界惩罚（禁购物、可选避战）。
    """
    pts = option.base_score

    # 显式强化标签风险语义，确保任何未来新增数据也保持严格风控。
    if '有代价' in option.marks and option.advice == '不推荐':
        pts -= 5.0
    if '可能失败' in option.marks:
        pts -= 5.0
    if '触发战斗' in option.marks and avoid_combat:
        pts -= 20.0
    if option.spend_risk and avoid_spend:
        pts -= 12.0

    # 当两个选项静态得分相近（如同型奖励或纯叙事/同型战斗）时，按队伍偏好做微调（不越过风险档位）。
    pref_set = {t for t in preferred_tags if t and t != '自动'}
    team_set = {t for t in team_tags if t}
    for tag in option.preference_tags:
        if tag in pref_set:
            pts += 3.0
        elif tag in team_set:
            pts += 1.5
    if '生存' in option.preference_tags and not has_healer and option.advice == '推荐':
        pts += 1.0
    return round(pts, 2)


def _heuristic_score(raw_option: str, *, avoid_spend: bool = True) -> float:
    """未匹配到已知事件表时的保守兜底语义打分。"""
    norm = normalize_event_text(raw_option)
    pts = 0.0
    if any(w in norm for w in _AVOID_KEYWORDS):
        pts -= 40.0
    if any(w in norm for w in _SAFE_KEYWORDS):
        pts += 15.0
    if avoid_spend and any(w in norm for w in _SPEND_WORDS) and '不买' not in norm:
        pts -= 50.0
    return round(pts, 2)


def _extract_team_hints(team) -> tuple[tuple[str, ...], bool]:
    if team is None:
        return (), False
    try:
        from src.daily_flow.modules.hotel_strategy import build_profile
        profile = build_profile(team)
        ranked = sorted(profile.tag_weights.items(), key=lambda kv: -kv[1])
        return tuple(k for k, _ in ranked[:4]), profile.has_healer
    except Exception:
        return (), False


def choose_event_option(
    options: Iterable[str],
    *,
    speaker: str | None = None,
    line: str | None = None,
    title: str | None = None,
    team=None,
    preferred_tags: Iterable[str] = (),
    avoid_combat: bool = False,
    avoid_spend: bool = True,
) -> EventChoice:
    """从当前画面 OCR 读到的事件选项列表中选出最高期望、最低风险的选项索引。

    返回 `EventChoice(index, event_id, event_title, matched_option, scores, used_strategy, reason)`。
    """
    opts = tuple(str(o or '').strip() for o in options)
    if not opts:
        return EventChoice(0, None, None, None, (), False, '无可选事件项')

    team_tags, has_healer = _extract_team_hints(team)
    ev = match_event(opts, speaker=speaker, line=line, title=title)
    scores: list[float] = []
    matched_infos: list[EventOptionInfo | None] = []

    if ev is not None:
        used_targets: set[str] = set()
        for raw in opts:
            norm = normalize_event_text(raw)
            best_op: EventOptionInfo | None = None
            best_sim = 0.0
            for op in ev.options:
                nop = normalize_event_text(op.option)
                if nop in used_targets:
                    continue
                sim = _option_match_score(norm, nop)
                if sim > best_sim:
                    best_sim = sim
                    best_op = op
            if best_op is not None:
                used_targets.add(normalize_event_text(best_op.option))
                scores.append(score_event_option(
                    best_op,
                    preferred_tags=preferred_tags,
                    team_tags=team_tags,
                    has_healer=has_healer,
                    avoid_combat=avoid_combat,
                    avoid_spend=avoid_spend,
                ))
                matched_infos.append(best_op)
            else:
                scores.append(_heuristic_score(raw, avoid_spend=avoid_spend))
                matched_infos.append(None)

        best_idx = max(range(len(opts)), key=lambda i: (scores[i], matched_infos[i] is not None, -i))
        picked = matched_infos[best_idx]
        if picked is not None:
            detail = '/'.join(
                f'{(matched_infos[i].option if matched_infos[i] else opts[i])}({scores[i]:+.1f})'
                for i in range(len(opts))
            )
            return EventChoice(
                index=best_idx,
                event_id=ev.event_id,
                event_title=ev.title,
                matched_option=picked.option,
                scores=tuple(scores),
                used_strategy=True,
                reason=f'[{ev.title}] 选「{picked.option}」（{picked.advice}：{picked.reason}）| {detail}',
            )

    # 未知事件兜底：仍优先检查是否唯一对应全局无重名选项表，否则走安全启发式规则。
    for raw in opts:
        norm = normalize_event_text(raw)
        owners = OPTION_OWNER.get(norm)
        if owners and len(owners) == 1:
            op = owners[0]
            scores.append(score_event_option(
                op,
                preferred_tags=preferred_tags,
                team_tags=team_tags,
                has_healer=has_healer,
                avoid_combat=avoid_combat,
                avoid_spend=avoid_spend,
            ))
            matched_infos.append(op)
        else:
            scores.append(_heuristic_score(raw, avoid_spend=avoid_spend))
            matched_infos.append(None)

    best_idx = max(range(len(opts)), key=lambda i: (scores[i], matched_infos[i] is not None, -i))
    picked = matched_infos[best_idx]
    used = picked is not None
    detail = '/'.join(f'{opts[i]}({scores[i]:+.1f})' for i in range(len(opts)))
    if picked is not None:
        reason = f'[{picked.event_title}] 选「{picked.option}」（{picked.advice}：{picked.reason}）| {detail}'
        return EventChoice(best_idx, picked.event_id, picked.event_title, picked.option, tuple(scores), True, reason)
    return EventChoice(
        index=best_idx,
        event_id=ev.event_id if ev else None,
        event_title=ev.title if ev else None,
        matched_option=None,
        scores=tuple(scores),
        used_strategy=used,
        reason=f'[未识别事件] 保守选「{opts[best_idx]}」| {detail}',
    )
