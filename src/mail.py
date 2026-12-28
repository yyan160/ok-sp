"""Mailbox indicators only; never retain a subject or the message body."""
from dataclasses import replace

from src.daily_observation import DONE, READY, UNKNOWN, Item, Observation

MAIL = '邮件'
READ, UNREAD = '已读', '未读'
MAIL_FEATURES = {
    'sp_mail_single_ready': '邮件 · 单领按钮已启用',
    'sp_mail_single_done': '邮件 · 当前附件已领',
    'sp_mail_all_ready': '邮件 · 全领按钮已启用',
    'sp_mail_selected': '邮件 · 所选行',
    'sp_mail_read': '邮件 · 已读标识',
    'sp_mail_unread': '邮件 · 未读标识（非通用红点）',
}
_BLOCKING_TEXT = {'已获得', '获得物品', 'ItemsObtained', 'Obtained', 'RewardsObtained', 'RewardObtained'}
_TITLE = (.015, .17, .025, .13)
_ASSET = (.31, .48, .67, .78)
_SINGLE = (.79, .95, .86, .96)
_ALL = (.15, .253, .86, .96)
_LIST = (.03, .29, .15, .84)


def _region(bounds):
    x0, x1, y0, y1 = bounds
    return x0, y0, x1, y1


MAIL_REGIONS = {
    'sp_mail_single_ready': _region(_SINGLE),
    'sp_mail_single_done': _region(_SINGLE),
    'sp_mail_all_ready': _region(_ALL),
    **dict.fromkeys(('sp_mail_selected', 'sp_mail_read', 'sp_mail_unread'), _region(_LIST)),
}


def _inside(item, bounds):
    x0, x1, y0, y1 = bounds
    return x0 < item.x < x1 and y0 < item.y < y1


def _count(words, labels, bounds):
    return sum(w.text in labels and _inside(w, bounds) for w in words)


def read_mail_crops(frame, read):
    """Send four isolated crops to OCR and restore frame-relative box offsets."""
    height, width = frame.shape[:2]
    for lx, rx, ty, by in (_TITLE, _ASSET, _SINGLE, _ALL):
        x0, x1 = int(lx*width), int(rx*width)
        y0, y1 = int(ty*height), int(by*height)
        for box in read(frame[y0:y1, x0:x1].copy()) or ():
            if (0 <= box.x <= x1-x0-box.width and 0 <= box.y <= y1-y0-box.height
                    and box.width > 0 and box.height > 0):
                yield box.copy(x_offset=x0, y_offset=y0)


def _button(marks, region, ready, done=None):
    hits = [m.text for m in marks if m.text in {ready, done} and _inside(m, region)]
    if len(hits) == 1:
        return READY if hits[0] == ready else DONE
    return UNKNOWN


def _read_status(marks):
    current = [m for m in marks if m.text == 'sp_mail_selected' and _inside(m, _LIST)]
    if len(current) != 1:
        return UNKNOWN
    states = [m.text for m in marks if m.text in {'sp_mail_read', 'sp_mail_unread'}
              and _inside(m, _LIST) and abs(m.y-current[0].y) < .019]
    if len(states) != 1:
        return UNKNOWN
    return READ if states[0] == 'sp_mail_read' else UNREAD


def inspect_mail(words, marks, *, verified_layout=True):
    if any(w.text in _BLOCKING_TEXT for w in words):
        return Observation()
    title_count = sum(w.text == 'Mail' and _inside(w, _TITLE) for w in words)
    if title_count:
        if not verified_layout or title_count != 1:
            return Observation()
        # Two independent footer/attachment regions guard against a story screen
        # titled Sparrow Mail, notifications, and isolated OCR words.
        attach = _count(words, {'Attachments'}, _ASSET) == 1
        single_count = _count(words, {'Claim'}, _SINGLE)
        single_label = single_count == 1
        all_label = _count(words, {'ClaimAll'}, _ALL) == 1
        if not (attach and (single_label or all_label)):
            return Observation()
        single = _button(marks, _SINGLE, 'sp_mail_single_ready', 'sp_mail_single_done')
        if single_count > 1 or (single == READY and not single_label) or (single == DONE and single_count):
            single = UNKNOWN
        all_state = _button(marks, _ALL, 'sp_mail_all_ready') if all_label else UNKNOWN
        selected = _read_status(marks)
        items = (
            Item('当前邮件附件', '单领按钮可见' if single_label else '未确认单领按钮',
                 '同区状态模板' if single != UNKNOWN else '可见不等于可点击或已领取', single, MAIL),
            Item('全部领取', '全领按钮可见' if all_label else '未确认全领按钮',
                 '同区启用模板' if all_state != UNKNOWN else '未确认按钮启用', all_state, MAIL),
            Item('所选邮件状态', selected, '仅接受同排专用模板，不依据红点', group=MAIL),
        )
        return Observation(MAIL, items, '公测英文布局 OCR', '不显示邮件正文，不执行任何操作。')
    # Native-language template route from the existing previews; not the
    # verified public English layout, and intentionally can only speak
    # about the current attachment region.
    titles = [w for w in words if w.text in {'邮件', '信箱', '邮箱'} and w.y < .3]
    if len(titles) != 1:
        return Observation()
    anchors = [m for m in marks if m.text == 'sp_mail_asset']
    texts = {w.text for w in words}
    if not anchors and not texts.intersection({'附件', '邮件附件', '重要信件', '一键领取', '全部领取'}):
        return Observation()
    state = UNKNOWN
    if len(anchors) == 1:
        x, y = anchors[0].x, anchors[0].y
        state = _button(marks, (x-.11, x+.11, y-.14, y+.14), 'sp_reward_ready', 'sp_reward_done')
    item = Item('邮件附件', '仅当前附件区', '同区状态模板' if state != UNKNOWN else '缺少唯一标志', state, MAIL)
    return Observation(MAIL, (item,), '本地模板候选' if anchors else 'OCR',
                       '简体中文布局尚未用公测实图核实，未确认其他邮件或到账。')


def confirm_mail(previous, observation):
    """Require agreement across two independent reads, no message identity claim."""
    if observation.page != MAIL:
        return Observation(note='请手动打开游戏邮件页，未确认邮件状态。')
    if previous == observation:
        return replace(observation, note=observation.note + ' 两次观察一致，不等于核对信件身份或到账。')
    return Observation(MAIL, tuple(replace(item, value='未确认', state=UNKNOWN, evidence='两次观察未一致')
                                   for item in observation.items), observation.source)
