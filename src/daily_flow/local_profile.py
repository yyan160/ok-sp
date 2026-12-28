"""正式包内置国服 PC 布局。已有本地配置始终优先。"""
import json
from pathlib import Path

from src.daily_flow.modules.reward_ui import Profile, PC, LOCKED, OBSERVE_SIGNIN, SINGLE_CLAIM_MANUAL_DISMISS
from src.daily_flow.template_match import Feature

DEFAULT_PROFILE_PATH = Path('configs/daily-test-profile.json')
BUNDLED_MANIFEST = Path(__file__).resolve().parents[2] / 'assets/templates.sha256'
SIGNIN_ANCHORS = (
    ('home', Feature('sp_auto_home_anchor', (0, 0, .15, .12))),
    ('menu', Feature('sp_auto_menu_anchor', (.10, .24, .30, .32))),
)


def _signin_profile(config):
    if not isinstance(config, dict):
        raise ValueError('signin 配置必须是对象')
    scope = config.get('scope', LOCKED)
    if scope == LOCKED:
        return Profile()
    if scope not in (OBSERVE_SIGNIN, SINGLE_CLAIM_MANUAL_DISMISS):
        raise ValueError('本地测试配置不允许该签到执行范围')
    days = config.get('days', [3])
    if (not isinstance(days, list) or not days or len(set(days)) != len(days)
            or any(type(day) is not int or not 1 <= day <= 7 for day in days)):
        raise ValueError('签到日期模板配置无效')
    steps = {'native_timestamp', 'native_privacy'} | {f'signin:day{day:02}' for day in days}
    if scope == SINGLE_CLAIM_MANUAL_DISMISS:
        steps |= {'signin:claim', 'signin:overlay'}
    icons = tuple((day, Feature(f'sp_auto_sign_icon_{day:02}', (.48, .63, .58, .80)))
                  for day in days)
    return Profile(verified_steps=frozenset(steps), close_point=None, sign_icons=icons,
                   navigation_anchors=SIGNIN_ANCHORS, execution_scope=scope)


def _mail_profile(config):
    if not isinstance(config, dict):
        raise ValueError('mail 配置必须是对象')
    if config.get('scope', LOCKED) != LOCKED:
        raise ValueError('邮件自动执行尚未开放，仅支持 locked')
    return Profile()


def load_local_profiles(path=None):
    target = Path(path or DEFAULT_PROFILE_PATH)
    if not target.exists():
        if path is not None or not BUNDLED_MANIFEST.is_file():
            return {}
        data = {'layout': PC}
    else:
        try:
            data = json.loads(target.read_text(encoding='utf8'))
        except (OSError, ValueError) as error:
            raise ValueError('本地测试配置无法读取') from error
    if data == {'layout': PC}:
        return {key: Profile(execution_scope=PC, close_point=(960, 998))
                for key in ('signin', 'mail', 'reputation', 'achievement', 'roam', 'detective')}
    if not isinstance(data, dict) or set(data) - {'signin', 'mail'}:
        raise ValueError('本地测试配置包含未知字段')
    profiles = {}
    if 'signin' in data:
        profiles['signin'] = _signin_profile(data['signin'])
    if 'mail' in data:
        profiles['mail'] = _mail_profile(data['mail'])
    return profiles
