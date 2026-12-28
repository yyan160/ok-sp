"""待核验记录的只读解析：从已经读出的字节解析字段、校验时间和格式（#120）。

纯函数，不读写文件、不碰租约和归档，也不导入界面或游戏驱动；文件读写、标记和归档仍在
journal.py。返回值与拆分前 journal.py 中的同名私有函数逐项相同，journal.py 原名继续可用。
"""
from datetime import datetime
import json
import re

DAILY, COFFEE, VINE_SHOP, LEGACY_ESTATE, BLOCKER = 'daily', 'coffee', 'vine_shop', 'legacy_estate', 'blocker'

HOTEL_FREE = {'hotel_weekly': '每周报酬', 'hotel_points': '积分兑换'}

# begin 写入的完整字段；多一个（如 updated_at、overlay_close_attempted）或少一个都不撤销。
UNSENT_FIELDS = frozenset({'token', 'module_id', 'action_id', 'target_key', 'expected_page',
                           'expected_effect', 'created_at', 'uncertain'})
BAD_FORMAT = '记录格式异常'

LEGACY_LINE = re.compile(r'(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2}) (可获得奖励|当前可领取)')
ID = re.compile(r'[A-Za-z0-9_.-]{1,32}')
LONG_DIGITS = re.compile(r'\d{6,}')
# begin 和 mark_uncertain 写出的时间：datetime.now().astimezone().isoformat(timespec='seconds')。
CREATED = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}')
MAX_OFFSET = 14 * 3600

# 只有模块、动作、页面和目标都对得上，才能把记录移出全局保护。
_CLAIMS = {
    'mail': {('reward_mail', 'mail_all'), ('reward_mail', 'mail_claim')},
    'reputation': {('reward_menu', 'rep_entry'), ('menu_second', 'menu_back'),
                   ('reward_reputation', 'rep_level'), ('reward_reputation', 'rep_claim')},
    'achievement': {('reward_menu', 'menu_arrow'), ('menu_second', 'achievement_entry'),
                    ('menu_second', 'menu_back'), ('reward_achievement', 'achievement_claim')},
    'signin': {('reward_sign', 'signin_claim'), ('reward_events', 'calendar_claim')},
    'roam': {('reward_roam', 'roam_claim'), ('reward_roam', 'footprint_claim')},
    'detective': {('pass_track', 'pass_track_claim'), ('pass_tasks', 'pass_tasks_claim')},
}
_OPERATIONS = {
    'gift': {('gift_buy', 'gift_shop', 'gift_shop_confirm'), ('gift_give', 'gift', 'gift_submit')},
    'training': {('training_reward', 'single', 'training_confirm'), ('training_reward', 'double', 'training_confirm'),
                 ('training_restart', 'result', 'training_retry'), ('energy_potion', 'amount', 'energy_confirm')},
    # 周本（重案回顾）领奖与历练共用精力账：只有该模块、该页面和目标都匹配才归到
    # weekly_review 分项，其余未知记录继续留在全局保护，不能借新增分项绕过。
    'weekly_review': {('weekly_reward', '永恒与瞬息', 'weekly_claim_confirm'),
                      ('weekly_reward', '告别与焚毁', 'weekly_claim_confirm')},
    'hotel': {('hotel_reward', 'result', '单倍领取'), ('hotel_reward', 'result', '双倍领取')},
    'hotel_perks': {('activate', '会员特权', '激活')},
    'hotel_refresh': {('refresh', kind + '选择', '刷新') for kind in ('催化剂', '礼宾卡', '纪念品')},
    'riding': {('riding_reward', 'result', 'riding_claim')},
    'street': {('street_reward', 'result', 'street_claim')},
    'vine': {('vine_reward', 'result', 'vine_claim')},
    'estate_assist': {('assist_claim', '城市地产', 'assist_claim'), ('assist_again', '协助报告', 'assist_again'),
                      ('assist_start', '角色列表', 'assist_start')},
    'estate': {('income', '城市地产', '当前可领取'), ('bonus', '城市地产', '可获得奖励')},
    **{kind: {('claim', name, 'reward')} for kind, name in HOTEL_FREE.items()},
}


def record_kind(record):
    """调用前已核对完整字段和令牌。"""
    if is_vine_shop_record(record):
        return VINE_SHOP
    if is_coffee_reward_record(record):
        return COFFEE
    module, action = record['module_id'], record['action_id']
    page, target = record['expected_page'], record['target_key']
    if module in _CLAIMS and re.fullmatch(module + r'-[1-9]\d{0,4}', action) and (page, target) in _CLAIMS[module]:
        return module
    if (action, page, target) in _OPERATIONS.get(module, ()):
        return module
    if module == 'exploration' and action.startswith('open-') and action[5:] and page == 'world' and target.strip():
        return module
    return DAILY


def valid_time(value) -> bool:
    """格式与 begin 写出的一致，且是真实存在的日期时间，时区偏移不超过 ±14:00。"""
    if not isinstance(value, str) or not CREATED.fullmatch(value):
        return False
    try:
        offset = datetime.fromisoformat(value).utcoffset()
    except ValueError:
        return False
    return offset is not None and abs(offset.total_seconds()) <= MAX_OFFSET


def is_vine_shop_record(record) -> bool:
    """局内红藤商店的购买、出售或更换记录（可迁移到红藤商店作用域）。"""
    return (isinstance(record, dict) and record.get('module_id') == 'vine'
            and record.get('expected_page') == 'shop'
            and (record.get('action_id'),record.get('target_key')) in (
                ('shop_upgrade','vine_upgrade'),('shop_sell','vine_sell'),('shop_refresh','vine_refresh'))
            and isinstance(record.get('token'), str)
            and record['token'].startswith('vine:'+record['action_id']+':'))


def is_coffee_reward_record(record) -> bool:
    """咖啡工坊领奖记录（可迁移到咖啡作用域）。"""
    return (isinstance(record, dict) and record.get('module_id') == 'coffee'
            and record.get('action_id') == 'coffee_reward'
            and record.get('expected_page') == 'result'
            and record.get('target_key') == 'coffee_claim'
            and isinstance(record.get('token'), str)
            and record['token'].startswith('coffee:coffee_reward:'))


def json_record_fields(kind: str, data: bytes):
    """返回 (operation, created_at, status, 拒绝原因)。

    只认可 begin 写出的完整结构：UNSENT_FIELDS 全部存在且为字符串，令牌为「模块:动作:数字」，
    创建时间为标准格式；另外只允许 mark_uncertain 的 updated_at 和 reserve_overlay_close 的
    overlay_close_attempted。缺字段、类型不对或带其他字段时只列出、不可归档。
    """
    refusal = '记录字段不完整、格式不对或与所在文件类型不符，不能在助手内归档；请保留原记录并联系维护者。'
    try:
        record = json.loads(data.decode('utf8'))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return '', '', BAD_FORMAT, '记录不是有效的 JSON，无法核对身份，不能在助手内归档。'
    if not isinstance(record, dict):
        return '', '', BAD_FORMAT, refusal
    created = record.get('created_at')
    created = created if valid_time(created) else ''
    module_id, action_id, token = record.get('module_id'), record.get('action_id'), record.get('token')
    extra = set(record) - UNSENT_FIELDS
    valid = (UNSENT_FIELDS <= set(record)
             and all(isinstance(record[key], str) for key in UNSENT_FIELDS)
             and extra <= {'updated_at', 'overlay_close_attempted'}
             and ('updated_at' not in record or valid_time(record['updated_at']))
             and record.get('overlay_close_attempted', True) is True
             and bool(created)
             and ID.fullmatch(module_id) and ID.fullmatch(action_id)
             and not LONG_DIGITS.search(module_id + ':' + action_id)
             and re.fullmatch(re.escape(f'{module_id}:{action_id}:') + r'\d{1,20}', token)
             and record['target_key'] and record['expected_page'])
    if valid and kind != DAILY:
        valid = record_kind(record) == kind
    if not valid:
        return '', created, BAD_FORMAT, refusal
    status = '结果不明（运行时已标记）' if record['uncertain'] else '已提交，未见核验回执'
    return f'{module_id}:{action_id}', created, status, ''


def legacy_fields(data: bytes):
    """estate-pending.txt 的唯一可核对格式：UTF-8 单行「YYYY-MM-DD HH:MM:SS 可获得奖励|当前可领取」。

    地产实机输入和子会话地产自引入以来只写这一种格式（time.strftime + 动作名，无换行）。
    空文件、无法解码或其他内容只列出、不可归档。
    """
    refusal = '地产记录内容不是可核对的格式（应为「日期 时间 可获得奖励/当前可领取」），不能在助手内归档。'
    try:
        text = data.decode('utf8')
    except UnicodeDecodeError:
        return '', '', BAD_FORMAT, refusal
    match = LEGACY_LINE.fullmatch(text)
    if not match:
        return '', '', BAD_FORMAT, refusal
    try:
        datetime.strptime(f'{match.group(1)} {match.group(2)}', '%Y-%m-%d %H:%M:%S')
    except ValueError:
        return '', '', BAD_FORMAT, refusal
    action = 'bonus' if match.group(3) == '可获得奖励' else 'income'
    return f'estate:{action}', f'{match.group(1)}T{match.group(2)}', '已提交，未见核验回执', ''
