"""破幕记录里会出现的名字，用来改正认错的字。"""
import re
from unicodedata import normalize

FIVE = ('灰姑娘', '厄什栗', '红蔷薇', '雷可司', '库拉蒂', '汀思黎', '摩戈', '馨西亚二世', '雾宁', '海基',
        '石中流火之谜', '血洗礼之谜', '隐秘齿轮之谜', '秩序与罚之谜', '爱与死之谜', '骑士精神之谜', '午间梦之谜')
FOUR = ('法索', '阿芙', '格林', '劳伦', '尔阁', '边沁', '咯噔队长', '蓝舌', '考狄莱', '梭闪', '菲斯', '古科')
OTHER = tuple(name+'之谜' for name in (  # 四星和三星的武器，星级看画面上的颜色
    '假真心', '繁盛辉光', '办公室', '堇花凋零', '始圣母', '心跳率', '细针脚', '象牙塔', '野家族', '机械造物', '断尾',
    '糊涂', '醇厚', '铅弹', '馥郁', '功勋', '守护', '宝匣', '螯肢', '重金', '秘教', '炮声', '狂速', '硬币', '刃风',
    '婉歌', '异类', '尖啸'))
STARS = {**dict.fromkeys(OTHER, 0), **dict.fromkeys(FOUR, 4), **dict.fromkeys(FIVE, 5)}


def closest(text):
    """认出来的字 → 名单里的名字；名单里没有就原样返回，不猜。

    只差一个字、而且名单里只有一个这么像的才改。两个字的名字差一个字，和新出的名字分不开，也不改。"""
    text = re.sub(r'\s', '', normalize('NFKC', text))
    near = [name for name in STARS if len(name) == len(text) and sum(a != b for a, b in zip(name, text)) == 1]
    if text in STARS or len(near) != 1:
        return text
    own = near[0].removesuffix('之谜')
    return near[0] if len(own) > 2 or text.startswith(own) else text
