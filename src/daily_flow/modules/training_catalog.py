"""国服历练两级目录。只在同一帧同时核对分类、关卡名、标价和前往按钮。"""

GROUPS = {
    '日常筹备': ('实战锻炼', '动机分析', '资金筹集'),
    '潜质探索': ('燃烧实验', '凝结实验', '电激实验', '重力实验', '辐射实验', '纯化实验', '腐化实验'),
    '行装整顿': ('狼王的狩猎', '督察的管制', '乱党的骚动', '滚石的炮火'),
    '手法积累': ('英雄的道路', '护卫的刚韧', '凶手的执意', '亡者的谕示', '救星的援手', '证人的裁决'),
    '重案回顾': ('永恒与瞬息',),
}

# 录像中列出的名称。地图是否支持直达，仍由独立的地图检查决定。
_TABS = {
    '日常筹备': ('prep_entry', 424, ('book', 'catalog_analysis', 'catalog_money')),
    '潜质探索': ('potential', 520, ('flame', 'catalog_ice', 'catalog_electric', 'gravity',
                                  'catalog_radiation', 'catalog_pure', 'catalog_decay')),
    '行装整顿': ('gear', 618, ('wolf', 'catalog_inspector', 'riot', 'catalog_stone')),
    '手法积累': ('catalog_method', 716, ('catalog_hero', 'catalog_guard', 'catalog_killer',
                                      'catalog_oracle', 'catalog_savior', 'catalog_witness')),
}
NEEDS = tuple('training_'+key for key in (
    'catalog_active', 'catalog_method', 'catalog_price', 'catalog_gear_price',
    *(key for _, _, names in _TABS.values() for key in names if key.startswith('catalog_')),
))


def category(target):
    return next((group for group, names in GROUPS.items() if target in names), None)


def list_target(frame, hit, target, read=None):
    """read(box) 返回 [(文字, x, y)]：其他尺寸的画面缩小后标价笔画对不齐，模板未过线时改为要求正好读到 30；分类名同理。"""
    group = category(target)
    if group not in _TABS or frame is None or frame.shape[:2] != (1080, 1920):
        return None

    def find(key, x, y, r, b, threshold=.86):
        return hit('training_'+key, x, y, r, b, threshold=threshold)

    if not find('heading', 560, 182, 784, 290, .90) or find('notice', 878, 360, 1046, 476):
        return None

    def price30(key, x, y, r, b):
        point = find(key, x, y, r, b)
        if point or read is None:
            return point
        # 右侧约 60×44 只含数字，不带左边的精力图标。
        words = read((r-60, (y+b)//2-22, r, (y+b)//2+22))
        return words[0][1:] if len(words) == 1 and words[0][0] == '30' else None

    # 左栏在选择末端分类时整体上移，活动花饰必须和当前分类文字在同一行。
    tab_key, base_y, titles = _TABS[group]
    tab = find(tab_key, 267, base_y-70, 462, base_y+37)
    if not tab and read is not None:  # 选中后字样描边变化，同样只认完整的分类名
        names = [w for w in read((267, base_y-70, 462, base_y+37)) if w[0] == group]
        tab = names[0][1:] if len(names) == 1 else None
    active = find('catalog_active', 244, 280, 303, 830, .82)
    if not tab or not active:
        return None
    if abs(tab[1]-active[1]-10) > 9:
        if target == '实战锻炼' and find('target', 510, 276, 805, 382):
            if find('exercise', 548, 590, 780, 694):
                point = find('route', 1455, 587, 1610, 722, .83)
                if point:
                    return 'list', point
        return 'prep', tab

    index = GROUPS[group].index(target)
    if group == '行装整顿':
        x = 673 + 283*index
        if (find(titles[index], x-148, 284, x+19, 365)
                and price30('catalog_gear_price', x+65, 293, x+137, 367)):
            point = find('gear_go', x-62, 790, x+64, 880, .83)
            if point:
                return 'list', point
        return None

    # 播放记录 090354 第 2100 帧：潜质探索最后一项滚动后上移约 76 像素。
    # 按实际标题定位同列卡片，不能在未露出的底部按钮位置盲点。
    x = 871 + 379*(index%3)
    title = find(titles[index], x-141, 287, x+51, 785, .85)
    if not title:
        return None
    button_y = title[1]+135
    if target == '腐化实验' and 804 < button_y < 904:
        return 'scroll', (1160, 672)
    if not 360 <= button_y <= 804:
        return None
    point = find('go' if group == '日常筹备' else 'potential_go',
                 x-52, button_y-29, x+53, button_y+29, .83)
    price = point and price30('catalog_price', x-133, button_y-27, x-53, button_y+27)
    if (point and price and abs(point[1]-price[1]) <= 6
            and 80 <= point[0]-price[0] <= 104
            and (frame[point[1]-9:point[1]+9, x-50:x-28, :3].min(axis=2) > 155).mean() > .75):
        return 'list', point
    return None
