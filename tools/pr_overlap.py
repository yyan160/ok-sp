"""列出一个 PR 与同一目标分支其他开放 PR 的共同文件（#253）。只读，只取 GitHub 元数据和变更文件清单。

  Actions：python3 -I -B tools/pr_overlap.py            事件取自 GITHUB_EVENT_PATH，写入 GITHUB_STEP_SUMMARY
  本机：   python -I -B tools/pr_overlap.py --repo 所有者/仓库 --pr 编号 [--output 文件]
           令牌取自环境变量 GITHUB_TOKEN 或 GH_TOKEN，可不给（匿名每小时只有 60 次请求）

不检出、不运行 PR 的代码，不评论、不打标签。只比较文件：文件相同可能改的是不同函数，文件不同也可能依赖同一接口。
取不全时写「未完整检查」，不当作没有重叠。有重叠、取不全或内部出错都返回 0，不阻止合并；摘要写不出去才返回 1。

标题、路径、作者和正文都来自贡献者：进入摘要前全部转义，日志只写数字和固定文字，链接只由已核对的仓库名和编号拼成。
"""
import argparse
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase
import http.client
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request

PER_PAGE = 100
FILE_CAP = 3000            # GitHub 每个 PR 最多给出的文件数
MAX_REQUESTS = 300         # 一次检查的请求上限。Actions 的令牌每个仓库每小时共 1000 次
MAX_SECONDS = 240
TIMEOUT = 20
MAX_BODY = 20 * 1024 * 1024
SUMMARY_BYTES = 900 * 1024  # GitHub 的上限是每步 1 MiB
PATHS_SHOWN = 50           # 每组最多列出的路径数

# 与 tools/pr_recheck.py 的全局清单一致（有测试核对）。本文件单独检出运行，不能导入它。
MANIFEST_PATTERNS = ('assets/templates.sha256', 'assets/templates/*', 'tools/verify_release.py',
                     'requirements*.txt', 'pyappify.yml', '.github/workflows/*', 'tests/__init__.py',
                     'i18n/*')
DOC_PATTERNS = ('*.md', 'docs/*', 'context/*', 'tasks/*', '.github/ISSUE_TEMPLATE/*', 'TEST-RESULT.txt')
GROUPS = ('业务代码', '测试', '模板或清单', '文档')

REPO_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]{0,99}/[A-Za-z0-9._-]{1,100}')
SHA_RE = re.compile(r'[0-9a-f]{40}|[0-9a-f]{64}')


class Incomplete(Exception):
    """取不到或取不全。原因是固定文字，不含服务器返回的内容。stop 表示后面的请求也不必再发，retry 表示可以重试。"""

    def __init__(self, reason, stop=False, retry=False):
        super().__init__(reason)
        self.stop, self.retry = stop, retry


# ---- 读取 GitHub ----

class NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟随跳转，否则令牌会被带到别的地址。"""

    def redirect_request(self, *_args, **_kwargs):
        return None


class GitHub:
    """只发 GET。请求数、总时间和单次大小都有上限；5xx、超时和内容不完整时重试一次。"""

    def __init__(self, repo, token='', api='https://api.github.com', *, limit=MAX_REQUESTS, open_url=None,
                 clock=time.monotonic, sleep=time.sleep):
        if not REPO_RE.fullmatch(repo or ''):
            raise ValueError('仓库名无效')
        if not re.fullmatch(r'https://[A-Za-z0-9.-]+(:\d+)?(/[A-Za-z0-9._/-]*)?', api):
            raise ValueError('API 地址无效')
        self.root = f'{api.rstrip("/")}/repos/{repo}'
        self.token, self.limit, self.sleep, self.clock = token, limit, sleep, clock
        self.open = open_url or urllib.request.build_opener(NoRedirect).open
        self.deadline = clock() + MAX_SECONDS
        self.used = 0
        self.remaining = None      # GitHub 报告的本小时剩余次数

    def left(self):
        return self.limit - self.used

    def get(self, path):
        """返回 (JSON, 是否还有下一页)。"""
        for attempt in (1, 2):
            try:
                return self._get(path)
            except Incomplete as exc:
                if attempt == 2 or not exc.retry:
                    raise
                self.sleep(1)

    def _get(self, path):
        if self.used >= self.limit:
            raise Incomplete('已到本次检查的请求上限', stop=True)
        if self.clock() >= self.deadline:
            raise Incomplete('已到本次检查的时限', stop=True)
        self.used += 1
        headers = {'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28',
                   'User-Agent': 'pr-overlap'}
        if self.token:
            headers['Authorization'] = f'Bearer {self.token}'
        try:
            with self.open(urllib.request.Request(self.root + path, headers=headers), timeout=TIMEOUT) as reply:
                self._note(reply.headers)
                body = reply.read(MAX_BODY + 1)
                link = reply.headers.get('Link') or ''
        except urllib.error.HTTPError as exc:
            with exc:
                self._note(exc.headers)
                raise self._refused(exc.code) from None
        except (OSError, http.client.HTTPException):
            raise Incomplete('连接失败、超时或内容中断', retry=True) from None
        if len(body) > MAX_BODY:
            raise Incomplete('返回内容过大')
        try:
            return json.loads(body.decode('utf-8')), 'rel="next"' in link
        except (ValueError, RecursionError):
            raise Incomplete('返回内容不完整或无法解析', retry=True) from None

    def _note(self, headers):
        value = (headers or {}).get('X-RateLimit-Remaining') or ''
        if value.isascii() and value.isdigit():
            self.remaining = int(value[:9])

    def _refused(self, code):
        if code == 429 or code == 403 and self.remaining == 0:
            return Incomplete(f'GitHub 限流（HTTP {code}）', stop=True)
        if code in (401, 403):
            return Incomplete(f'权限不足或被限流（HTTP {code}）', stop=True)
        if code >= 500:
            return Incomplete(f'GitHub 出错（HTTP {code}）', retry=True)
        return Incomplete(f'GitHub 拒绝请求（HTTP {code}）')

    def pages(self, path, most=None, keep=lambda item: item):
        """读完所有页。以 Link 和本页条数两种方式判断有没有下一页。most 为最多页数，keep 只留下需要的字段。"""
        items, page = [], 1
        while True:
            data, more = self.get(f'{path}{"&" if "?" in path else "?"}per_page={PER_PAGE}&page={page}')
            if not isinstance(data, list):
                raise Incomplete('返回内容格式不符')
            if more and not data:
                raise Incomplete('分页中断')
            items += map(keep, data)
            if not more and len(data) < PER_PAGE or not data:
                return items
            page += 1
            if most and page > most:
                return items


def text(value):
    return value if isinstance(value, str) else ''


def count(value):
    return value if type(value) is int and value >= 0 else None


def pull(data):
    """只取用到的字段并核对类型。"""
    try:
        number, head, base = count(data['number']), data['head'], data['base']
        if not number or not SHA_RE.fullmatch(text(head['sha'])) or not text(base['ref']):
            raise Incomplete('返回内容格式不符')
        return {
            'number': number, 'head': head['sha'], 'base': base['ref'],
            'base_sha': base['sha'] if SHA_RE.fullmatch(text(base.get('sha'))) else '',
            'open': data.get('state') == 'open', 'draft': data.get('draft') is True,
            'title': text(data.get('title')), 'body': text(data.get('body')),
            'author': text((data.get('user') or {}).get('login')), 'updated': text(data.get('updated_at')),
            'changed': count(data.get('changed_files')),
        }
    except (KeyError, TypeError, AttributeError):
        raise Incomplete('返回内容格式不符') from None


def paths_of(items):
    """文件清单中的全部路径。重命名同时算新旧两个路径。返回 {路径: 是否来自重命名}。"""
    paths = {}
    for item in items:
        name = text(item.get('filename')) if isinstance(item, dict) else ''
        if not name:
            raise Incomplete('文件清单格式不符')
        renamed = item.get('status') == 'renamed'
        old = text(item.get('previous_filename'))
        if renamed and not old:
            raise Incomplete('重命名缺少原路径')
        for path in (name, old) if renamed else (name,):
            paths[path] = paths.get(path, False) or renamed
    return paths


def slim(item):
    """丢掉每个文件的 patch 等内容，只留路径和状态。"""
    if not isinstance(item, dict):
        return item
    return {key: item.get(key) for key in ('filename', 'previous_filename', 'status')}


def files_of(api, pr):
    """返回 (路径, 不完整的原因)。拿到一部分也返回，供列出已知的重叠。"""
    items = api.pages(f'/pulls/{pr["number"]}/files', most=FILE_CAP // PER_PAGE, keep=slim)
    paths = paths_of(items)
    names = {item['filename'] for item in items}  # 翻页错位时会有重复，按不同文件名计
    if pr['changed'] is None:
        return paths, '没有给出文件总数，无法核对'
    if len(names) != pr['changed']:
        why = f'超过接口上限 {FILE_CAP} 个' if pr['changed'] > FILE_CAP else '数量不符'
        return paths, f'共 {pr["changed"]} 个文件，只取到 {len(names)} 个（{why}）'
    return paths, ''


# ---- 比较 ----

def group_of(path):
    if any(fnmatchcase(path, pattern) for pattern in MANIFEST_PATTERNS):
        return '模板或清单'
    if path.startswith('tests/'):
        return '测试'
    if any(fnmatchcase(path, pattern) for pattern in DOC_PATTERNS):
        return '文档'
    return '业务代码'


NO_BUDGET = '未检查：剩余请求数不够，优先检查了最近更新的 PR'
# 只引用整行吻合的几种写法。后文随时可能改口，程序看不出来，所以只引用并请人核对，不说谁先谁后。
# 匹配前先把「#2、#3」这样的编号串换成一个 #，下面的 # 都代表一串编号。
HEADINGS = {'关联', '关联pr', '依赖', '前置依赖', '合并顺序'}
REFS = re.compile(r'#[0-9]{1,9}(?: ?[、,，和] ?#[0-9]{1,9})*')
CARD = re.compile(r'(?:part of|closes|fixes|refs|关联卡?) ?#[。.]?', re.I)
WORDING = re.compile(
    r'(?:part of #[。.] ?)?(?:(?:本 ?pr|本卡|本分支) ?)?(?:(?:请|必须|需要|需|须) ?)?(?:'
    r'(?P<order>依赖于?|叠在|先合[入并]) ?[：:]? ?(?:pr ?)?# ?(?:之?上)?(?:[（(]原 ?#[）)])?(?:[，,] ?请?先合[入并] ?#)?|'
    r'(?P<split>拆分自|拆自) ?[：:]? ?(?:pr ?)?#(?:[（(]原 ?#[）)])?'
    r'(?: ?切片 ?[a-z0-9]{1,3}|[，,] ?切片 ?[a-z0-9]{1,3}[：:][^#]*)?|'
    r'(?:关联 ?(?:pr ?)?[：:]? ?)?(?P<part>#)[（(]拆分项?(?:[，,] ?不会?关闭 ?#)?[）)])[。.]?', re.I)
MARK = re.compile(r'^(?:[-*+]|[0-9]{1,2}[.)]) ')
NUMBER = re.compile('#([0-9]{1,9})')
LINE = 300  # 更长的行不当作依据


def mentions(body, repo):
    """正文中写明的依赖或拆分关系：{编号: (是否拆分, 引用)}。引用只由固定词和编号拼成。

    只看顶格的整行，上方到最近的标题之间也只能是认得的行，标题本身和上级标题都要认得，下面紧跟别的文字也不算。
    其他行或标题里又出现某个编号时（例如「更正：不再依赖 #2」），该编号不算。各行只扫描一次。"""
    body = body[:200_000]
    kept, position = [], 0  # 去掉 HTML 注释；没有结束的留着，下面遇到 < 就不再当作依据
    while (start := body.find('<!--', position)) >= 0 and (end := body.find('-->', start)) >= 0:
        kept.append(body[position:start])
        position = end + 3
    body, pull = ''.join(kept) + body[position:], f'https://github.com/{repo}/pull/'
    body = re.sub(rf'\[#([0-9]{{1,9}})\]\({re.escape(pull)}\1\)', r'#\1', body).replace(pull, '#')  # 指向别处的链接不算
    found, refused, headings, usable, last, apart = {}, set(), [], True, [], True
    for line in body.split('\n'):
        line = line.rstrip(' \t\r')  # 全角空格等不算空行
        if not line:
            apart = True
            continue
        follows = last if not apart or line[0] in ' \t' else []  # 本行紧跟在依据下面，或缩进在它下面
        last, apart = [], False
        if line[0] == '#' and (level := len(line) - len(line.lstrip('#'))) < 7 and line[level:level + 1] in ('', ' '):
            headings = [item for item in headings if item[0] < level]
            headings.append((level, line.strip('# ：:').replace(' ', '').lower() in HEADINGS))
            usable = all(known for _, known in headings)
            refused.update(map(int, NUMBER.findall(line)))
            continue
        if '<' in line or '```' in line or '~~~' in line:  # 可能在标签或代码块里，不分辨到哪里结束，之后都不当作依据
            headings, usable = [(0, False)], False
        if usable and len(line) <= LINE:
            text = MARK.sub('', line.replace('**', ''), 1)
            groups, shape = REFS.findall(text), REFS.sub('#', text)
            whole = shape.count('#') == len(groups)  # 排除没有填编号的「依赖 #」
            if whole and (match := WORDING.fullmatch(shape)):
                word = match['order'] or match['split'] or ''
                target = groups[shape[:match.start(match.lastgroup)].count('#')]
                last = [int(number) for number in re.findall('[0-9]+', target)]
                for number in last:
                    found.setdefault(number, (not match['order'], f'{word} #{number}' if word else f'#{number}（拆分…'))
                continue
            if CARD.fullmatch(shape):
                continue
        usable = False
        refused.update(follows, map(int, NUMBER.findall(line)))
    return {number: quote for number, quote in found.items() if number not in refused}


def relation(me, other):
    """引用正文写明的关系并请人核对。不判断先后。"""
    mine, theirs = me['mentions'].get(other['number']), other['mentions'].get(me['number'])
    quotes = [f'#{pr["number"]} 的正文写有「{found[1]}」' for pr, found in ((me, mine), (other, theirs)) if found]
    if not quotes:
        return '', '没有识别到可引用的依赖或拆分关系，协调顺序待确认'
    quoted = '；'.join(quotes) + '，合并顺序请打开正文核对'
    if any(found and found[0] for found in (mine, theirs)):
        return quoted, '可能有拆分关系，顺序待确认。后合入的一方请同步目标分支，避免把已拆出的改动再次带入'
    return quoted, '双方都写了依赖，顺序待确认' if mine and theirs else '顺序待确认'


def inspect(api, repo, number, event_head=''):
    """返回一次比较的全部结果，不抛出 Incomplete。"""
    result = {'repo': repo, 'number': number, 'me': None, 'problems': [], 'others': [], 'partial': False}
    problems = result['problems']
    try:
        me = result['me'] = pull(api.get(f'/pulls/{number}')[0])
        if me['number'] != number:
            raise Incomplete('返回的不是所查的 PR')
        if event_head and event_head != me['head']:
            problems.append('触发本次检查之后，本 PR 又有新提交，按最新提交比较')
        if not me['open']:
            result['closed'] = True
            return result
        # 按创建时间排，翻页期间有 PR 更新也不会错位；再按最近更新决定先查哪些。
        listed = [pull(item) for item in api.pages('/pulls?state=open&sort=created&direction=asc')]
    except Incomplete as exc:
        problems.append(f'无法读取 PR 信息：{exc}')
        return result
    others = {pr['number']: pr for pr in listed if pr['open'] and pr['base'] == me['base'] and pr['number'] != number}
    result['others'] = rows = [dict(pr, why='', common={}) for pr in
                               sorted(others.values(), key=lambda pr: (pr['updated'], pr['number']), reverse=True)]
    mine, blocked = {}, ''
    try:
        mine, why = files_of(api, me)
        if why:
            problems.append(f'本 PR 的文件清单不完整：{why}')
            result['partial'] = True
    except Incomplete as exc:
        problems.append(f'本 PR 的文件清单取不全：{exc}')
        blocked = '本 PR 的文件清单取不全'
    result['mine'] = len(mine)
    reserve = 1 + (len(listed) // PER_PAGE + 1)  # 留给最后的复核
    for row in rows:
        if blocked:
            row['why'] = f'未检查：{blocked}'
            continue
        if api.left() < 2 + reserve:
            row['why'] = NO_BUDGET
            continue
        try:
            detail = pull(api.get(f'/pulls/{row["number"]}')[0])
            row.update({key: detail[key] for key in ('head', 'base', 'base_sha', 'open', 'draft', 'title', 'body',
                                                     'author', 'changed')})
            pages = min(row['changed'] or 1, FILE_CAP) // PER_PAGE + 1
            if api.left() < pages + reserve:
                row['why'] = NO_BUDGET
                continue
            theirs, row['why'] = files_of(api, row)
            row['files'] = len(theirs)
            row['common'] = {path: mine[path] or theirs[path] for path in mine.keys() & theirs.keys()}
        except Incomplete as exc:
            row['why'] = f'取不全：{exc}'
            if exc.stop:
                blocked = str(exc)
    if not blocked:
        recheck(api, result)
    else:
        problems.append(f'没有复核提交是否变化：{blocked}')
    return result


def recheck(api, result):
    """比较结束后再读一次，期间有变化的写明。"""
    me, problems = result['me'], result['problems']
    try:
        now = pull(api.get(f'/pulls/{me["number"]}')[0])
        listed = {pr['number']: pr for pr in map(pull, api.pages('/pulls?state=open&sort=created&direction=asc'))}
    except Incomplete as exc:
        problems.append(f'没有复核提交是否变化：{exc}')
        return
    if (now['head'], now['base'], now['open']) != (me['head'], me['base'], True):
        problems.append('比较期间本 PR 有新提交、更换了目标分支或已关闭，请以下一次检查为准')
        result['partial'] = True
    elif now['base_sha'] != me['base_sha']:
        problems.append('比较期间目标分支有更新')
    known = {row['number'] for row in result['others']}
    for row in result['others']:
        later = listed.get(row['number'])
        if later is None or later['base'] != me['base']:
            row['why'] = join(row['why'], '比较期间已关闭或更换了目标分支')
        elif later['head'] != row['head']:
            row['why'] = join(row['why'], '比较期间有新提交')
    added = [n for n, pr in listed.items() if pr['base'] == me['base'] and n not in known and n != me['number']]
    if added:
        problems.append('比较期间新开了 PR，未检查：' + '、'.join(f'#{n}' for n in sorted(added)[:20]))


def join(*parts):
    return '；'.join(part for part in parts if part)


# ---- 摘要 ----

def safe(value, limit=200):
    """把贡献者可控的文字变成纯文本：控制、换行、双向和零宽字符换成 �，标点全部写成 HTML 实体，外加 <code>。

    放在 <code> 里，GitHub 不会把 @用户、#编号或网址变成提及和链接。"""
    if len(value) > limit:
        value = value[:limit] + '…'
    shown = ''.join('\ufffd' if unicodedata.category(c)[0] == 'C' or unicodedata.category(c) in ('Zl', 'Zp') else c
                    for c in value)
    return '<code>' + ''.join(c if c.isalnum() or c in ' -/…\ufffd' or ord(c) > 127 else f'&#{ord(c)};'
                              for c in shown) + '</code>'


def short(sha):
    return f'`{sha[:10]}`' if SHA_RE.fullmatch(sha) else '未知'


def link(result, number, suffix=''):
    return f'[#{number}](https://github.com/{result["repo"]}/pull/{number}{suffix})'


def describe(result, pr):
    return f'{link(result, pr["number"])}{"（草稿）" if pr["draft"] else ""} {safe(pr["title"], 120)}，作者 {safe(pr["author"] or "未知", 40)}'


def listing(common):
    """共同文件按组列出。"""
    lines = []
    for group in GROUPS:
        paths = sorted(path for path in common if group_of(path) == group)
        if not paths:
            continue
        lines.append(f'- {group} {len(paths)} 个')
        lines += [f'  - {safe(path)}{"（重命名）" if common[path] else ""}' for path in paths[:PATHS_SHOWN]]
        if len(paths) > PATHS_SHOWN:
            lines.append(f'  - 另有 {len(paths) - PATHS_SHOWN} 个未列出')
    return lines


def render(result, api, now):
    """生成 Markdown 摘要。"""
    me, others, problems = result['me'], result['others'], result['problems']
    for pr in [me, *others] if me else []:
        pr['mentions'] = mentions(pr['body'], result['repo'])  # 每个正文只解析一次
    head = ['## PR 文件重叠提示', '']
    stamp = now.astimezone(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S')
    unread = [row for row in others if row['why']]
    overlap = [row for row in others if row['common']]
    if result.get('closed'):
        verdict = '本 PR 已关闭，没有比较。'
    elif (problems or unread) and overlap:
        verdict = f'**未完整检查。** 已发现与 {len(overlap)} 个开放 PR 有共同文件，**可能还有未列出的重叠**，原因见下。'
    elif problems or unread:
        verdict = '**未完整检查。** 已取得的部分中没有发现共同文件，**不能当作没有重叠**，原因见下。'
    elif overlap:
        verdict = f'与 {len(overlap)} 个开放 PR 有共同文件，可能需要协调。共同文件不等于实际冲突，可能改的是不同函数。'
    elif others:
        verdict = f'与同一目标分支的 {len(others)} 个开放 PR 没有共同文件。仅代表文件层面，不同文件也可能依赖同一接口。'
    else:
        verdict = '同一目标分支没有其他开放 PR。'
    head += [verdict, '']
    if me:
        head += [f'- 本次 PR：{describe(result, me)}',
                 f'- 本 PR 提交 {short(me["head"])}；目标分支 {safe(me["base"], 100)}，GitHub 记录的提交 {short(me["base_sha"])}（可能滞后）']
        if 'mine' in result:
            head.append(f'- 本 PR 涉及 {result["mine"]} 个路径，重命名按新旧两个路径计')
    head.append(f'- 比对时间：{stamp}（北京时间）')
    left = '' if api.remaining is None else f'，本小时剩余 {api.remaining} 次'
    head.append(f'- API 请求 {api.used} 次，上限 {api.limit} 次{left}')
    if problems:
        head += ['', '### 未完整检查的原因', '', *(f'- {problem}' for problem in problems)]
    blocks = []
    for row in overlap:
        quoted, advice = relation(me, row)
        lines = [f'### 与 {link(result, row["number"])} 有 {len(row["common"])} 个共同文件', '',
                 f'- {describe(result, row)}', f'- 参与比较的提交 {short(row["head"])}']
        if row['why']:
            lines.append(f'- **未完整检查**：{row["why"]}')
        if quoted:
            lines.append(f'- {quoted}')
        blocks.append([*lines, f'- {advice}', '', *listing(row['common']), ''])
    rest = [row for row in others if row['why'] and not row['common']]
    if rest:
        blocks.append(['### 未完整检查的 PR', '', '以下 PR 不能当作没有重叠：', '',
                       *(f'- {describe(result, row)}，提交 {short(row["head"])}：{row["why"]}' for row in rest), ''])
    clear = [row for row in others if not row['why'] and not row['common']]
    if clear:
        lines = (['### 已取得的部分中没有共同文件的 PR', '', '本 PR 的文件清单不完整或已变化，不能当作没有重叠。', '']
                 if result['partial'] else ['### 没有共同文件的 PR', '', '仅代表文件层面。', ''])
        for row in clear:
            quoted = relation(me, row)[0]
            lines.append(f'- {describe(result, row)}，提交 {short(row["head"])}{"。" + quoted if quoted else ""}')
        blocks.append([*lines, ''])
    tail = ['---', '只提示，不阻止合并，也不代表已检查实际冲突。本摘要由 PR 自身的工作流生成，'
            'PR 改了 `.github/workflows/` 时不能作准。PR 有合并冲突时 GitHub 不会运行本检查，没有看到它不代表没有重叠。']
    return fit(head, blocks, tail)


def fit(head, blocks, tail, limit=SUMMARY_BYTES):
    """超过大小上限时按整行截断并写明。"""
    end = '\n'.join(tail) + '\n'
    note = '\n\n**摘要过长，后面的内容没有显示，不能当作没有重叠。**\n\n'
    room = limit - len((note + end).encode())
    out, size, cut = [], 0, False
    for line in ['\n'.join(head), '', *(line for block in blocks for line in block)]:
        size += len(line.encode()) + 1
        if size > room:
            cut = True
            break
        out.append(line)
    return '\n'.join(out) + (note if cut else '\n') + end


FAILED = '## PR 文件重叠提示\n\n**未检查。** {}\n\n这不代表没有重叠，也不影响合并。\n'


def say(line):
    """按 UTF-8 写标准输出，不受控制台编码影响。日志只写数字和固定文字：
    贡献者可控的内容若以 :: 开头，会被当成工作流命令。"""
    sys.stdout.buffer.write(line.encode('utf-8'))
    sys.stdout.buffer.flush()


def target(args):
    """返回 (仓库, 编号, 事件中的提交)。"""
    if args.repo or args.pr:
        if not args.repo or not args.pr:
            raise ValueError('--repo 和 --pr 须同时给出')
        return args.repo, args.pr, ''
    with open(os.environ['GITHUB_EVENT_PATH'], encoding='utf-8') as handle:
        event = json.load(handle)
    number = count(event['pull_request']['number'])
    if not number:
        raise ValueError('事件中没有 PR 编号')
    head = text(event['pull_request']['head']['sha'])
    return os.environ['GITHUB_REPOSITORY'], number, head if SHA_RE.fullmatch(head) else ''


def main(argv=None, open_url=None, now=None):
    for stream in (sys.stdout, sys.stderr):  # Windows 控制台可能不是 UTF-8，帮助和参数错误会显示不了中文
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser(description='列出与其他开放 PR 的共同文件，只读')
    parser.add_argument('--repo')
    parser.add_argument('--pr', type=int)
    parser.add_argument('--output', help='摘要写入的文件，默认为 GITHUB_STEP_SUMMARY，都没有时写到标准输出')
    parser.add_argument('--max-requests', type=int, default=MAX_REQUESTS)
    args = parser.parse_args(argv)
    try:
        repo, number, head = target(args)
        api = GitHub(repo, os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN') or '',
                     limit=args.max_requests, open_url=open_url)
        result = inspect(api, repo, number, head)
        summary = render(result, api, now or datetime.now(timezone.utc))
        bad = bool(not result.get('closed') and (result['problems'] or any(row['why'] for row in result['others'])))
        note = f'PR #{number}：比较了 {len(result["others"])} 个开放 PR，' \
               f'{sum(bool(row["common"]) for row in result["others"])} 个有共同文件，请求 {api.used} 次'
    except Exception as exc:  # 只写类型，原文可能含贡献者可控的内容
        summary, bad = FAILED.format(f'脚本内部出错（{type(exc).__name__}）。'), True
        note = f'内部出错（{type(exc).__name__}）'
    path = args.output or os.environ.get('GITHUB_STEP_SUMMARY')
    try:
        if path:
            with open(path, 'a', encoding='utf-8', newline='\n') as handle:
                handle.write(summary)
        else:
            say(summary)
            return 0
    except OSError as exc:
        say(f'::error::PR 重叠摘要写入失败（{type(exc).__name__}）\n')
        return 1
    say(('::warning::未完整检查。' if bad else '') + note + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
