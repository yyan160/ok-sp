"""待核验记录只读解析的金标准对照（#120）。

tests/journal_parse_golden.json 由拆分前的 src/daily_flow/journal.py 对同一批合成输入生成，
每个用例存结果的 SHA-256 前 16 位（输入由本文件确定性生成，不入库）；
拆分后的纯解析模块和 journal.py 的重新导出必须逐项给出相同结果，经由列表、摘要和核对提示的
完整只读路径（含脱敏）也必须相同。全部为合成数据，只在临时目录读写。

重新生成（仅在有意改变解析规则时）：python -m tests.test_journal_parse --regenerate
"""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

GOLDEN = Path(__file__).with_name('journal_parse_golden.json')
ACCOUNT, UID, LOCAL = '某玩家账号', '1234567890', 'C:\\Users\\某玩家\\ok-sp'


def _record(module, action, target, page, **extra):
    record = {'token': f'{module}:{action}:1766000000000000001', 'module_id': module, 'action_id': action,
              'target_key': target, 'expected_page': page, 'expected_effect': '合成预期',
              'created_at': '2026-12-19T20:00:00+08:00', 'uncertain': ''}
    record.update(extra)
    return record


BASES = {
    'mail': _record('mail', 'mail-1', 'mail_all', 'mail'),
    'signin': _record('signin', 'signin-2', 'signin_claim', 'signin'),
    'training': _record('training', 'training_reward', 'training_confirm', 'reward'),
    'training_restart': _record('training', 'training_restart', 'training_retry', 'result'),
    'riding': _record('riding', 'riding_reward', 'riding_claim', 'result'),
    'vine_reward': _record('vine', 'vine_reward', 'vine_claim', 'result'),
    'coffee': _record('coffee', 'coffee_reward', 'coffee_claim', 'result'),
    'vine_upgrade': _record('vine', 'shop_upgrade', 'vine_upgrade', 'shop'),
    'vine_sell': _record('vine', 'shop_sell', 'vine_sell', 'shop'),
}
TIMES = ['2026-12-19T20:00:00+08:00', '2028-02-29T12:00:00+08:00', '2026-12-19T20:00:00+14:00',
         '2026-12-19T20:00:00-14:00', '2026-12-19T20:00:00+05:45', '2026-12-19T20:00:00+00:00',
         '2026-02-31T12:00:00+08:00', '2026-01-01T35:77:00+99:59', '2026-12-19T20:00+08:00',
         '2026-12-19T20:00:00.5+08:00', '2026-12-19T20:00:00:00+08:00', '2026-12-19T20:00:00',
         '2026-12-19T20:00:00Z', '2026-12-19T20:00:00+14:01', '2026-12-19T20:00:00-14:30',
         '2026-12-19T24:00:00+08:00', '2026-12-19T20:00:60+08:00', '2025-02-29T12:00:00+08:00',
         f'{LOCAL} {UID}', '', ' 2026-12-19T20:00:00+08:00', '２０２６-12-19T20:00:00+08:00']


def json_cases():
    """(名称, 字节)。覆盖各模块正常记录、后续字段、缺字段、类型、令牌、标识、时间、个人信息和损坏截断。"""
    cases = []

    def add(name, value):
        data = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False, indent=2).encode('utf8')
        cases.append((name, data))

    for name, base in BASES.items():
        add(f'{name}/plain', base)
        add(f'{name}/uncertain', {**base, 'uncertain': f'发送异常：{LOCAL} {ACCOUNT} {UID}'})
        add(f'{name}/updated', {**base, 'uncertain': 'x', 'updated_at': '2026-12-19T20:01:00+08:00'})
        add(f'{name}/overlay', {**base, 'overlay_close_attempted': True})
    mail = BASES['mail']
    for key in sorted(mail):
        add(f'missing/{key}', {k: v for k, v in mail.items() if k != key})
        add(f'type/{key}', {**mail, key: 3})
        add(f'none/{key}', {**mail, key: None})
    for index, value in enumerate(TIMES):
        add(f'created/{index}', {**mail, 'created_at': value})
        add(f'updated/{index}', {**mail, 'updated_at': value})
    for index, token in enumerate(['mail:mail-1:', 'mail:mail-1:12x', 'mail:mail-2:1', 'mail-1:1',
                                   'mail:mail-1:' + '9' * 21, 'mail:mail-1:' + '9' * 20, f'mail:mail-1:{UID}']):
        add(f'token/{index}', {**mail, 'token': token})
    for index, (module, action) in enumerate([(f'u{UID}', 'mail-1'), ('m' * 33, 'mail-1'), ('m' * 32, 'mail-1'),
                                              ('邮件', 'mail-1'), ('mail', 'mail 1'), ('', 'mail-1'),
                                              ('mail', f'a{UID}')]):
        add(f'id/{index}', {**mail, 'module_id': module, 'action_id': action, 'token': f'{module}:{action}:1'})
    coffee, upgrade = BASES['coffee'], BASES['vine_upgrade']
    for key, value in (('target_key', 'other'), ('expected_page', 'shop'), ('action_id', 'coffee_rewards'),
                       ('module_id', 'coffees'), ('token', 'coffee:coffee_rewardx:1')):
        add(f'coffee_shape/{key}', {**coffee, key: value})
    for index, (action, target) in enumerate([('shop_upgrade', 'vine_sell'), ('shop_sell', 'vine_upgrade'),
                                              ('shop_buy', 'vine_buy')]):
        add(f'vine_shape/{index}', {**upgrade, 'action_id': action, 'target_key': target,
                                    'token': f'vine:{action}:1'})
    add('vine_shape/page', {**upgrade, 'expected_page': 'result'})
    add('vine_shape/token', {**upgrade, 'token': 'vine:shop_sell:1'})
    add('extra/unknown', {**mail, 'extra': 1})
    add('extra/overlay_string', {**mail, 'overlay_close_attempted': 'yes'})
    add('extra/overlay_false', {**mail, 'overlay_close_attempted': False})
    add('empty/target', {**mail, 'target_key': ''})
    add('empty/page', {**mail, 'expected_page': ''})
    add('pii/effect', {**mail, 'expected_effect': f'{ACCOUNT} 领取 {UID} {LOCAL}'})
    add('pii/target', {**mail, 'target_key': f'{ACCOUNT}{UID}'})
    add('pii/created', {**mail, 'created_at': f'待核文件={LOCAL}\\evil.json 操作=a:b'})
    add('pii/action', {**mail, 'action_id': f'待核文件={UID}', 'token': f'mail:待核文件={UID}:1'})
    full = json.dumps(BASES['coffee'], ensure_ascii=False, indent=2).encode('utf8')
    for cut in (0, 1, 2, 10, len(full) // 2, len(full) - 2, len(full) - 1):
        add(f'truncated/{cut}', full[:cut])
    add('corrupt/broken', b'{broken')
    add('corrupt/list', b'[1, 2]')
    add('corrupt/string', b'"text"')
    add('corrupt/null', b'null')
    add('corrupt/number', b'42')
    add('corrupt/bad_utf8', b'\xff\xfe\x00{')
    add('corrupt/bom', b'\xef\xbb\xbf' + full)
    add('corrupt/nested', {'record': BASES['mail']})
    add('corrupt/duplicate_keys', full[:-1] + b', "token": "mail:mail-1:1"}')
    return cases


def legacy_cases():
    texts = ['2026-12-18 08:30:00 可获得奖励', '2026-12-18 23:59:59 当前可领取', '2028-02-29 00:00:00 可获得奖励',
             '2026-02-31 08:30:00 可获得奖励', '2026-13-40 08:30:00 可获得奖励', '2026-12-18 24:00:00 当前可领取',
             '2026-12-18 08:30:00 其他', '2026-12-18 08:30 可获得奖励', '2026-12-18 08:30:00 可获得奖励\n',
             ' 2026-12-18 08:30:00 可获得奖励', '2026-12-18 08:30:00 可获得奖励\n多余', '2026-12-18  08:30:00 可获得奖励',
             f'旧格式 {ACCOUNT} {UID} {LOCAL}', '']
    cases = [(f'legacy/{index}', text.encode('utf8')) for index, text in enumerate(texts)]
    cases += [('legacy/bad_utf8', b'\xff\xfe'), ('legacy/gbk', '2026-12-18 08:30:00 可获得奖励'.encode('gbk')),
              ('legacy/bom', '\ufeff2026-12-18 08:30:00 可获得奖励'.encode('utf8'))]
    return cases


TIME_VALUES = TIMES + [None, 3, 3.5, b'2026-12-19T20:00:00+08:00', ['2026-12-19T20:00:00+08:00']]


def _encode(data: bytes) -> str:
    return base64.b64encode(data).decode('ascii')


def compute(parse, journal_module, report_module) -> dict:
    """对全部合成输入计算解析结果和完整只读路径结果。parse 提供被测的解析函数。"""
    kinds = (journal_module.DAILY, journal_module.COFFEE, journal_module.VINE_SHOP)
    out = {'json': [], 'legacy': [], 'time': [], 'predicates': [], 'listing': []}
    for name, data in json_cases():
        for kind in kinds:
            out['json'].append([name, kind, _encode(data), list(parse.json_record_fields(kind, data))])
        try:
            record = json.loads(data.decode('utf8'))
        except (UnicodeDecodeError, ValueError):
            record = data.decode('latin1')
        out['predicates'].append([name, parse.is_coffee_reward_record(record), parse.is_vine_shop_record(record)])
    for name, data in legacy_cases():
        out['legacy'].append([name, _encode(data), list(parse.legacy_fields(data))])
    for value in TIME_VALUES:
        out['time'].append([repr(value), parse.valid_time(value)])
    # 完整只读路径：写进临时目录对应文件，经 list_pending_records、摘要和核对提示（含脱敏）。
    files = {journal_module.DAILY: 'daily-pending.json', journal_module.COFFEE: 'daily-pending-coffee.json',
             journal_module.VINE_SHOP: 'daily-pending-vine-shop.json'}
    with TemporaryDirectory() as tmp:
        folder = Path(tmp) / 'configs'
        folder.mkdir()
        journal = journal_module.ActionJournal(folder / 'daily-pending.json', folder / 'estate-pending.txt')
        entries = [(name, kind, files[kind], data) for name, data in json_cases() for kind in kinds]
        entries += [(name, journal_module.LEGACY_ESTATE, 'estate-pending.txt', data) for name, data in legacy_cases()]
        for name, kind, file_name, data in entries:
            (folder / file_name).write_bytes(data)
            [record] = journal_module.list_pending_records(journal)
            out['listing'].append([name, kind, record.kind, record.file_name, record.digest, record.operation,
                                   record.created_at, record.status, record.archivable, record.refusal,
                                   record.title, record.scope, record.check_hint(),
                                   report_module.record_summary(record)])
            (folder / file_name).unlink()
    return out


class _JournalParse:
    """拆分前的入口：journal.py 内的私有函数。拆分后同名对象应仍可从 journal.py 导入。"""

    def __init__(self, journal_module):
        self.json_record_fields = journal_module._json_record_fields
        self.legacy_fields = journal_module._legacy_fields
        self.valid_time = journal_module._valid_time
        self.is_coffee_reward_record = journal_module.ActionJournal._is_coffee_reward_record
        self.is_vine_shop_record = journal_module.ActionJournal._is_vine_shop_record


def _key(section, row):
    if section in ('json', 'listing'):
        return f'{row[0]}|{row[1]}'
    return row[0]


def fingerprints(data: dict) -> dict:
    import hashlib
    return {section: {_key(section, row): hashlib.sha256(json.dumps(row, ensure_ascii=False, sort_keys=True)
                                                        .encode('utf8')).hexdigest()[:16]
                      for row in rows}
            for section, rows in data.items()}


def _current(via_journal=False) -> dict:
    from src.daily_flow import journal, report
    if via_journal:
        return compute(_JournalParse(journal), journal, report)
    from src.daily_flow import journal_parse
    return compute(journal_parse, journal, report)


class JournalParseGoldenTests(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.golden = json.loads(GOLDEN.read_text(encoding='utf8'))

    def assert_same(self, actual):
        got = fingerprints(actual)
        rows = {section: {_key(section, row): row for row in values} for section, values in actual.items()}
        for section, expected in self.golden.items():
            self.assertEqual(sorted(got[section]), sorted(expected), section)
            changed = [(key, rows[section][key]) for key in expected if got[section][key] != expected[key]]
            self.assertEqual(changed, [], f'{section} 与拆分前结果不同')

    def test_new_module_matches_pre_refactor_golden(self):
        self.assert_same(_current())

    def test_journal_reexports_match_pre_refactor_golden(self):
        self.assert_same(_current(via_journal=True))

    def test_golden_covers_every_kind_and_keeps_redaction(self):
        listing = _current()['listing']
        self.assertEqual({row[1] for row in listing}, {'daily', 'coffee', 'vine_shop', 'legacy_estate'})
        self.assertTrue(any(row[8] for row in listing) and any(not row[8] for row in listing))
        shown = json.dumps([row[5:8] + row[9:] for row in listing], ensure_ascii=False)
        for secret in (ACCOUNT, UID, '某玩家', 'Users', 'evil', '1766000000000000001'):
            self.assertNotIn(secret, shown)

    def test_public_import_paths_still_work(self):
        from src.daily_flow.journal import (ARCHIVE_DIR_NAME, BLOCKER, COFFEE, DAILY, LEGACY_ESTATE, VINE_SHOP,
                                            ActionJournal, PendingRecord, list_pending_records)
        from src.daily_flow import journal, journal_parse
        self.assertIs(journal._json_record_fields, journal_parse.json_record_fields)
        self.assertIs(journal._legacy_fields, journal_parse.legacy_fields)
        self.assertIs(journal._valid_time, journal_parse.valid_time)
        self.assertEqual((DAILY, COFFEE, VINE_SHOP, LEGACY_ESTATE, BLOCKER),
                         ('daily', 'coffee', 'vine_shop', 'legacy_estate', 'blocker'))
        self.assertTrue(ActionJournal._is_coffee_reward_record(json.loads(json_cases()[0][1])) is False)
        self.assertTrue(callable(list_pending_records) and PendingRecord and ARCHIVE_DIR_NAME)


class JournalParsePurityTests(unittest.TestCase):
    def test_importing_parse_module_pulls_no_file_io_gui_or_driver_modules(self):
        # 子进程里只导入解析模块；用审计钩子确认导入后的解析调用不打开任何文件，并检查没有带进 GUI、
        # 游戏驱动或 journal 本体。
        code = r'''
import json, sys
before = set(sys.modules)
from src.daily_flow import journal_parse as P
def run():
    P.json_record_fields(P.DAILY, b'{"token": "mail:mail-1:1"}')
    P.json_record_fields(P.COFFEE, json.dumps({'created_at': '2026-12-19T20:00:00+08:00'}).encode())
    P.legacy_fields('2026-12-18 08:30:00 可获得奖励'.encode('utf8'))
    P.valid_time('2026-12-19T20:00:00+08:00')
run()  # 第一次调用时标准库可能按需导入（如 _strptime），导入模块会打开 .py 文件
loaded = sorted(set(sys.modules) - before)
opened = []
sys.addaudithook(lambda event, args: opened.append(event) if event in ('open', 'os.remove', 'os.rename',
                 'os.replace', 'os.link', 'os.mkdir', 'os.scandir', 'os.listdir', 'shutil.rmtree') else None)
run()
print(json.dumps({'loaded': loaded, 'opened': opened}))
'''
        root = str(Path(__file__).resolve().parents[1])
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, cwd=root, env=env,
                              timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(result['opened'], [])
        forbidden = ('PySide6', 'shiboken6', 'ok', 'win32', 'pywintypes', 'cv2', 'numpy', 'pynput',
                     'src.daily_flow.journal', 'src.daily_flow.actions', 'src.overview', 'src.preview',
                     'pathlib', 'shutil', 'tempfile')
        for name in result['loaded']:
            self.assertFalse(any(name == bad or name.startswith(bad + '.') for bad in forbidden), name)


def _regenerate(via_journal=True):
    data = fingerprints(_current(via_journal=via_journal))
    GOLDEN.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + '\n', encoding='utf8')
    print('wrote', GOLDEN, {key: len(value) for key, value in data.items()})


if __name__ == '__main__':
    if '--regenerate' in sys.argv:
        _regenerate()
    else:
        unittest.main()
