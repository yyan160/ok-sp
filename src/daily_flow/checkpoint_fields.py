"""断点文件及预算字段的共用校验。只接受最少信息，禁止写入敏感字段。"""
import re


# 禁止写入断点文件的隐私、截图和完整配置键
FORBIDDEN_CHECKPOINT_KEYS = frozenset({
    'account', 'username', 'uid', 'player_uid', 'password', 'token', 'cookie',
    'screenshot', 'screenshots', 'frame', 'frames', 'image', 'raw_config', 'full_config',
})
_LOCAL_PATH_PATTERNS = (
    re.compile(r'(?:^|[\s"\'])[A-Za-z]:[\\/]'),
    re.compile(r'\\\\[^\\]+\\'),
    re.compile(r'(?:^|[\s"\'])/(?:Users|home|root|etc|var|tmp)/', re.I),
)


class CheckpointError(ValueError):
    """断点文件读取、校验或保存错误（文字不含本机绝对路径）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def clean_text(value, what: str, *, required: bool = False, max_len: int = 200) -> str:
    if not isinstance(value, str):
        raise CheckpointError('corrupt', f'{what} 须为字符串')
    text = value.strip()
    if required and not text:
        raise CheckpointError('corrupt', f'{what} 不能为空')
    if len(text) > max_len:
        text = text[:max_len]
    for pat in _LOCAL_PATH_PATTERNS:
        if pat.search(text):
            raise CheckpointError('unsafe', f'{what} 不得包含本机绝对路径')
    return text


def non_neg_int(value, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise CheckpointError('corrupt', f'{what} 须为非负整数')
    return value


def optional_non_neg_int(value, what: str) -> int | None:
    if value is None:
        return None
    return non_neg_int(value, what)


def check_forbidden(mapping: dict, where: str) -> None:
    for key in mapping:
        if str(key).casefold() in FORBIDDEN_CHECKPOINT_KEYS:
            raise CheckpointError('unsafe', f'{where} 禁止写入敏感或冗余字段：{key}')
