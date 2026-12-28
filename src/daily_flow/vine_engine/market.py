# silverpalace-auto/market.py @ b796ac5d2939687ca2ad99cadac0b47c6dcb4973
# Copyright (c) 2026 Gloaming02 · MIT · licenses/silverpalace-auto-MIT.txt
"""Shop allowlist. Never buy seals or click an unrecognised offer."""
import re
from unicodedata import normalize
from .strategy import names
WEIGHTS={'弃子之冠':11,'二进之冠':13,'双射之冠':16,'同盟':12,'苦修':13,'节俭':14,'加冕':13,'饱和集':10,'穷途之冠':12,
'公信之冠':15,'孤行之冠':15,'稳定结构':13,'镜中之冠':10,'同乐之冠':10,'众者之冠':9,'流淌之冠':9,
'奇巧之冠':8,'白银生长':10,'群像':6,
'辐射':9,'同谋':10,'上流阶层':9,'孪生之冠':11,'双子之冠':8,'最后一战':10,
'安可':7,'亲与爱':9,'顺与从':8,'跳跃':7,'偶数至上':6,'奇数至上':6,'储君之冠':8,
'特权':9,'首秀':7,'默契之冠':8,'血亲之冠':7,'偶合之冠':7,'金月之冠':7,'霜雪之冠':7,'长风之冠':7,'血蔷之冠':7}
LAGER={'孤独拉格':('散证',10,2),'完美拉格':('族中秘闻',40,5),'四彩拉格':('四家族',40,4),
'琥珀拉格':('成对',15,2),'双料拉格':('双发',20,2),'同心拉格':('同族',15,3),
'五月拉格':('连环',30,3),'三花拉格':('三方',20,2),'烟熏拉格':('三二互证',25,3)}

EFFECTS = {
    '公信之冠': '将当前传闻类型等级总和x2增加至可信度当前可信度+0',
    '孤行之冠': '每打出1张未被计分的传闻,这名知情者获得+4可信度当前可信度+5',
    '稳定结构': '计分时,若恰好仅有2张传闻不参与计分,这名知情者获得+10可信度当前可信度+0',
    '群像': '所有传闻均视为人物传闻',
    '奇巧之冠': '奇数传闻(A、9、7、5、3)计分时+31传闻',
    '众者之冠': '打出的传闻包含三方类型+12可信度',
    '镜中之冠': '打出的传闻包含双发类型+10可信度',
    '同乐之冠': '打出的传闻包含同族类型+10可信度',
    '流淌之冠': '打出的传闻包含连环类型+12可信度',
    '白银生长': '回合结束时获得4则秘密线索',
}
RADIATE_CONFLICTS = {'二进之冠', '孤行之冠', '稳定结构', '弃子之冠'}


def matches_effect(name, desc):
    if name not in EFFECTS:
        return True
    text = ''.join(normalize('NFKC', desc).split()).replace('×', 'x')
    # 前后可有稀有度和强化说明，末尾的 +5 不能匹配 +50。
    return re.search(re.escape(EFFECTS[name]) + r'(?!\d)', text) is not None


def compatible(name, held):
    if name == '辐射':
        return not held & RADIATE_CONFLICTS
    if name in RADIATE_CONFLICTS:
        return '辐射' not in held
    return name != '群像' or bool(held & {'上流阶层', '首秀', '安可'})


def affordable(w,cost,money,rec,count=True,*,last=False):
    """Buy rule shared by pilot.shop and the simulator. cost 99 = price unread."""
    if cost>money or not 1<=cost<=18:return False
    if not last and money-cost<5 and w<10:return False  # keep a small reserve except for strong cards
    return not (rec and not count)  # a knower only when the 知情者 x/y count is on screen


def rate(st, n, desc):
    """Rate one offer after ok-sp has verified its name, slot and price."""
    weights = WEIGHTS
    held = names(st)
    slots = st['slots'] - len(st['knowers'])
    rnd = int((st.get('cur_round') or '1/1').split('/')[0])
    if n in LAGER:
        hand,blue,red=LAGER[n]
        if '提升' not in desc or hand not in desc:return None
        # A permanent upgrade consumes no knower slot. Prioritize actual usage.
        uses=st.get('played',{}).get(hand,0)
        w=8 if hand in ('散证','成对','双发') else 6
        w+=min(5,2*uses)
        if hand=='散证' and held & {'加冕','上流阶层','首秀'}:w+=2
        if hand=='成对' and '二进之冠' in held:w+=4
        if hand in ('成对','双发') and held&{'双射之冠','孪生之冠','双子之冠','默契之冠'}:w+=4
        if hand=='同族' and held&{'同盟','亲与爱','血亲之冠'}:w+=6
        if hand=='连环' and held&{'跳跃','顺与从'}:w+=5
        rec=None
    elif n in weights and n not in held and slots>0 and not (st.get('no_face') and n in ('加冕','上流阶层','首秀','安可')):  # these need J/Q/K in the deck
        if not compatible(n, held) or not matches_effect(n, desc):return None
        if n=='弃子之冠' and '每有1张不计分的传闻+20传闻' not in desc:return None
        w=weights[n]
        rec=dict(id={'穷途之冠':'qiongtu','同盟':'alliance','辐射':'radiate','苦修':'kuxiu'}.get(n,'named'),name=n)
        if re.search('恐惧[：:]',desc):rec['blue']=50;w+=5
        if re.search('狡猾[：:]',desc):rec['red']=10;w+=3
        if re.search('[愉怵]悦[：:]',desc):rec['joy']=1.5;w+=6
        if '加冕' in held and n=='安可':w+=9
        if n=='苦修' and rnd>8:w-=6
        if n=='白银生长' and rnd>6:w-=5
        if n=='群像':w+=8
        if n=='奇巧之冠' and '奇数至上' in held:w+=4
        if st.get('no_face') and n in ('偶合之冠','偶数至上','奇数至上','奇巧之冠'):w+=3
        if n=='同乐之冠' and '同盟' in held:w+=3
        if n=='流淌之冠' and '跳跃' in held:w+=3
        if n=='安可' and '上流阶层' in held:w+=5
        if n=='亲与爱' and '同盟' in held:w+=5
        if n in ('特权','跳跃','首秀','同盟','金月之冠','长风之冠','血蔷之冠','霜雪之冠','偶合之冠') and '双射之冠' in held:w-=3
        if n=='最后一战' and rnd>=7 and not (held & {'苦修','加冕','亲与爱','顺与从'}):w+=2
        if slots<=2 and w<11:w-=4
        if '宿命' in desc and w<10:w-=3
    else:return None
    return w, rec


def select_lagers(st, rows):
    """Prefer upgrades to the two most frequently played hand types."""
    played = st.get('played', {})
    top = sorted(played, key=played.get, reverse=True)[:2]
    main = {name for name in top if played[name] >= 2}
    if len(main) < 2:
        main.update(('成对', '双发'))
    return [row for row in rows if row[1] not in LAGER or LAGER[row[1]][0] in main]


# silverpalace-auto/market.py @ 4adeadae3c4447825361ec185c0d352c5e1f01ca
def sale_status(card):
    """Per instance only. None means no positive evidence of a sale."""
    desc = re.sub(r'\s+', '', card.get('desc') or '')
    if card.get('fated') or re.search(
            r'宿命|(?:无|不|禁).{0,3}(?:卖出|出售)|(?:卖出|出售)或', desc):
        return False
    value = card.get('sellable')
    return value if type(value) is bool else None
