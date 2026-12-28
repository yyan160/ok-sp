"""OK-SP 创意工坊。仅主动安装时才把包交给 ok-script。"""
from html import escape
from pathlib import Path
import re
from time import monotonic

from src import workshop, workshop_axis, workshop_installed, workshop_library
from src.workshop_cloud import Client, DEFAULT, Work

TITLE = '创意工坊'
VIEWS = [('浏览作品', 'all'), ('我的投稿', 'mine'), ('我的收藏', 'saved'), ('我的订阅', 'follow'),
         ('已安装', 'installed')]
SORT = [('最近更新', 'updated'), ('下载最多', 'downloads'), ('点赞最多', 'likes'), ('评分最高', 'rating')]
VOTES = [('liked', '点赞'), ('saved', '收藏'), ('follow', '订阅')]
WARNING = '插件可运行代码，请核对来源。'
STATUS = {'published': '已发布', 'pending': '待审核', 'rejected': '已退回', 'withdrawn': '已下架'}
# 桌面端认得的纯数据格式（#387、#378）。只在这里登记，不按投稿内容找处理函数。
AXES = tuple((workshop_axis.KIND, schema) for schema in workshop_axis.SCHEMAS)
PREVIEWS = dict.fromkeys(AXES, workshop_axis.preview)
# 按钮、安装函数和功能页入口。安装只返回本地名称和副本编号。
SAVERS = dict.fromkeys(AXES, ('安装到打轴', workshop_axis.install, '前往打轴'))
# 数据作品下载、校验失败时给玩家看的原因。只用固定说法，不回显投稿里的文字（#378）。
CHANGED = '下载到的内容和工坊登记的不一致，可能在传输中被改动，已拒绝。'
UNAVAILABLE = '这个版本现在不能下载，可能还没发布、已下架或需要升级助手。'
MISSING = '工坊没有返回这件作品，请刷新目录后再试。'
UNSUPPORTED = '助手暂不支持这种作品格式。'
MALFORMED = '作品内容不符合格式要求，需要作者更新，已拒绝。'
OFFLINE = '连不上工坊。有的网络打不开它，请换个网络或开代理后再试。'
UNWRITABLE = '「打轴」的文件夹写不进去，请检查磁盘空间和权限。'


def format_description(text):
    """工坊把分段压成全角空格。只在显示时分段，作者写的内容一律当作文字。"""
    if not text:
        return ''
    # 序号后要有空格，避免拆开版本和小数。原版弹窗用两个空格隔开作者和状态。
    marker = r'(?<![\w./-])\d{1,3}\.[ \t]+|· (?! )'
    blocks = []
    for line in text.replace('\r\n', '\n').replace('\r', '\n').split('\n'):
        if not line.strip():
            blocks.append('<p>&nbsp;</p>')
            continue
        for part in re.split(r'　+|(【[^【】]+】)|(?='+marker+r')', line):
            part = (part or '').strip()
            if not part:
                continue
            if part.startswith('【') and part.endswith('】'):
                blocks.append(f'<p class="heading">{escape(part[1:-1])}</p>')
            elif re.match(marker, part):
                mark, body = part.split(None, 1)
                space = '&nbsp;' * (3 if mark == '·' else 2)
                blocks.append(f'<p class="item">{mark}{space}{escape(body)}</p>')
            elif re.fullmatch('[0-9a-f]{64}', part):
                # 原版弹窗把校验值放在说明末尾。64 个字符不会自己换行，分成两行，避免整段文字被它撑宽。
                blocks.append(f'<p><code style="font-size: 12px">{part[:32]}<br>{part[32:]}</code></p>')
            else:
                blocks.append(f'<p>{escape(part)}</p>')
    return ('<style>p { margin: 0; line-height: 160% }'
            '.heading { margin-top: 8px; font-weight: bold; font-size: 15px }'
            '.item { margin-left: 20px; text-indent: -20px }</style>') + ''.join(blocks)


def data_problem(error):
    """把下载和校验时的异常归成一句玩家看得懂的原因。workshop_cloud 和处理函数的校验错误都是 ValueError。"""
    if not isinstance(error, ValueError):
        return OFFLINE  # requests 的连接、超时等错误
    text = str(error)
    if '摘要' in text or '响应超过限制' in text:
        return CHANGED
    if '不可下载' in text or '未找到公开作品' in text:
        return UNAVAILABLE
    if '请求未完成' in text or '未找到作品' in text:
        return MISSING
    if '不支持该作品类型' in text:
        return UNSUPPORTED
    return MALFORMED


def explained(operation, *, writing=False, item=None):
    """在后台任务里运行，失败时换成固定的原因再抛出：任务框架只把异常文字交给 on_error。

    writing：这一步只写本地文件，系统错误按写不进去说明，不当成网络问题。"""
    try:
        return operation()
    except workshop_installed.RecordError:
        raise
    except Exception as error:
        reason = UNWRITABLE if writing and isinstance(error, OSError) else data_problem(error)
        if item and reason in (MALFORMED, UNSUPPORTED):
            reason = f'作品格式或动作不符合要求。作者要求助手至少为 {item.minimum}，请升级助手或联系作者。'
        raise ValueError(reason) from None


def add_workshop(window):
    from ok.ui.qt.shell.lazy_page import LazyPage
    page = LazyPage(lambda: build_page(window, online=True))
    page.setObjectName('ok_sp_workshop')
    window.workshop_tab = page
    window.add_page(page, 'grid', TITLE, 'run')


def build_page(window, *, online=False, client=None, gallery=None):
    from PySide6.QtCore import Qt, QUrl, QTimer, QSize
    from PySide6.QtGui import QDesktopServices, QImage, QPainter, QPixmap, QLinearGradient, QColor
    from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLineEdit, QScrollArea,
                                   QSizePolicy, QVBoxLayout, QWidget)
    from ok import og
    from ok.core.plugin_staging import pending_plugin_changes
    from ok.core.script_packager import get_ok_import_folder, scan_import_folders
    from ok.ui.qt.kit import Button, Card, ComboBox, Dialog, Label, icon, show_toast, theme
    from src.start_queue import busy

    manager = window.plugin_tab

    def manage():
        window.switch_to(manager)

    def website(suffix=''):
        return QDesktopServices.openUrl(QUrl(client.origin+'/'+suffix))

    def in_use():
        return (manager._busy or getattr(window.app.start_controller, 'starting', False)
                or busy(og.executor))

    def installed():
        return {e['file_name'].casefold(): e['version'] if 'version' in e else '' for e in scan_import_folders()}

    def pending_ids():
        return {key.casefold(): change.get('phase') for key, change in pending_plugin_changes().items()}

    def cover(p):
        pix = QPixmap(224, 144)
        small = p.id == 'oksp-energy'
        gradient = QLinearGradient(0, 0, 224, 144)
        gradient.setColorAt(0, QColor('#412663' if small else '#13375b'))
        gradient.setColorAt(1, QColor('#aa5bd1' if small else '#358b9f'))
        painter = QPainter(pix)
        painter.fillRect(pix.rect(), gradient)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(255, 255, 255, 65))
        for radius in (44, 56, 87, 94, 118):
            painter.drawEllipse(112-radius, 72-radius, radius*2, radius*2)
        shape = 'bolt' if small else 'scan' if p.id=='oksp-coordinates' else 'grid'
        painter.drawPixmap(84, 44, icon(shape, '#ffffff').pixmap(56, 56))
        painter.end()
        pix.setDevicePixelRatio(2)
        return pix

    def combo(options, title):
        widget = ComboBox()
        widget.setAccessibleName(title)
        for label, value in options:
            widget.addItem(label, value)
        return widget

    def plain(text, role='secondary'):
        label = Label('', role, word_wrap=True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setText(text)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        return label

    class Workshop(QWidget):
        def __init__(self):
            super().__init__()
            self.running = False
            self.user = ''
            self.cards_by_id = {}
            self.images = {}
            self.items = ()
            self.rows = []
            self.login_key = None
            self.entries = []
            self.first = online
            self.tab = 'all'
            self.poller = QTimer(self)
            self.poller.setInterval(3500)
            self.poller.timeout.connect(self.check_pair)
            self.gallery = gallery(self, manage, website) if gallery else None
            if not self.gallery:
                self.original()
            theme.install(self)
            try:
                bundled = workshop.parse_catalog((workshop.ROOT / 'catalog.json').read_bytes())
            except (OSError, ValueError, RecursionError):
                bundled = ()
            self.bundled = bundled
            self.populate(bundled, '随包目录')

        def original(self):
            outer = QVBoxLayout(self)
            outer.setContentsMargins(24, 18, 24, 14)
            outer.setSpacing(12)
            header = QHBoxLayout()
            header.setSpacing(8)
            header.addWidget(Label(TITLE, 'display'))
            header.addStretch()
            self.header_buttons = []
            for name, glyph, callback in [('导入 ZIP', 'download', self.local_import),
                                           ('分享作品', 'plus', lambda: website('?share=1')),
                                           ('管理已安装', 'gear', manage),
                                           ('使用 GitHub 登录', 'github', self.login)]:
                b = Button(name, glyph, 'primary' if name == '分享作品' else 'secondary', 'small')
                b.clicked.connect(callback)
                b.full_text = name
                self.header_buttons.append(b)
                header.addWidget(b)
            self.local, self.share, self.manage, self.account = self.header_buttons
            outer.addLayout(header)
            tools = QHBoxLayout()
            self.view = combo(VIEWS, '浏览范围')
            self.view.currentIndexChanged.connect(self.fetch)
            self.category = combo([], '作品分类')
            self.category.setMaximumWidth(150)
            self.category.currentIndexChanged.connect(self.filter)
            self.sort = combo(SORT, '排序')
            self.sort.currentIndexChanged.connect(self.rebuild)
            for box in (self.view, self.category, self.sort):
                tools.addWidget(box)
            tools.addStretch()
            self.refresh = Button('刷新', 'refresh', 'secondary', 'small')
            self.refresh.clicked.connect(self.fetch)
            tools.addWidget(self.refresh)
            outer.addLayout(tools)
            search = QHBoxLayout()
            self.search = QLineEdit()
            self.search.setPlaceholderText('作品名、作者、标签或分享码 SP-123')
            self.search.setClearButtonEnabled(True)
            self.search.setAccessibleName('搜索作品')
            self.search.textChanged.connect(self.filter)
            search.addWidget(self.search, 1)
            self.tag = QLineEdit()
            self.tag.setPlaceholderText('精确标签')
            self.tag.setAccessibleName('精确标签')
            self.tag.setMaximumWidth(132)
            self.tag.textChanged.connect(self.filter)
            search.addWidget(self.tag)
            find = Button('搜索', 'search')
            find.clicked.connect(self.find)
            self.search.returnPressed.connect(self.find)
            search.addWidget(find)
            outer.addLayout(search)
            self.find_button = find
            self.info = plain('')
            outer.addWidget(self.info)
            self.scroll = QScrollArea()
            self.scroll.setFrameShape(QFrame.Shape.NoFrame)
            self.scroll.setWidgetResizable(True)
            self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            outer.addWidget(self.scroll, 1)
            self.library_area(outer)
            self.content = QWidget()
            self.content.setObjectName('scrollContents')
            self.scroll.setWidget(self.content)
            self.cards = QVBoxLayout(self.content)
            self.cards.setContentsMargins(0, 0, 6, 0)
            self.cards.setSpacing(10)
            self.cards.setAlignment(Qt.AlignmentFlag.AlignTop)
            self.count = plain('')
            footer = QHBoxLayout()
            footer.addWidget(self.count, 1)
            self.prev = Button('上一页', None, 'subtle', 'small')
            self.next = Button('下一页', None, 'subtle', 'small')
            self.prev.clicked.connect(lambda: self.filter(offset=self.offset-10))
            self.next.clicked.connect(lambda: self.filter(offset=self.offset+10))
            footer.addWidget(self.prev)
            footer.addWidget(self.next)
            link = Button('工坊网站', 'globe', 'subtle', 'small')
            link.clicked.connect(lambda: website())
            footer.addWidget(link)
            outer.addLayout(footer)

        def library_area(self, outer):
            self.library = QScrollArea()
            self.library.setFrameShape(QFrame.NoFrame)
            self.library.setWidgetResizable(True)
            self.library.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.library.hide()
            outer.addWidget(self.library, 1)

        def count_updates(self, entries):
            self.entries = entries
            count = sum(e.update for e in entries)
            if self.gallery:
                title = f'已安装 · {count}' if count else '已安装'
                self.view.set_options([text for text, _ in VIEWS[:-1]]+[title])
                self.view.set_current(self.view.current, False)
            else:
                title = f'已安装 · {count} 个更新' if count else '已安装'
                self.view.setItemText(self.view.findData('installed'), title)

        def library_mode(self, visible):
            self.library.setVisible(visible)
            for w in (self.search, self.category, self.sort, self.scroll):
                w.setVisible(not visible)
            if self.gallery:
                self.gallery.library_mode(visible)
            else:
                for w in (self.find_button, self.tag, self.count):
                    w.setVisible(not visible)
                self.prev.hide()
                self.next.hide()
            if visible:
                self.show_library()
            else:
                self.filter()

        def show_library(self):
            body = QWidget()
            body.setObjectName('scrollContents')
            cards = QVBoxLayout(body)
            cards.setContentsMargins(30 if self.gallery else 0, 10, 30 if self.gallery else 6, 14)
            cards.setSpacing(14)
            heading = QHBoxLayout()
            heading.addWidget(plain(f'共 {len(self.entries)} 套战斗轴 · 更新前会先核对版本' if self.entries
                                    else '还没有从工坊安装战斗轴。'), 1)
            plugins = Button('插件在这里管理', None, 'subtle', 'small')
            plugins.clicked.connect(manage)
            heading.addWidget(plugins)
            cards.addLayout(heading)
            for item in self.entries:
                row = item.row
                card = self.gallery.local_card(row) if self.gallery else Card()
                layout = QVBoxLayout(card)
                layout.setContentsMargins(164 if self.gallery else 18, 16, 18, 16)
                layout.setSpacing(7)
                title = QHBoxLayout()
                title.addWidget(plain(item.name or row.title, 'subtitle'), 3)
                state = plain(item.state, 'strong')
                state.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                title.addWidget(state, 4)
                layout.addLayout(title)
                place = '官方工坊' if row.origin == DEFAULT else row.origin
                layout.addWidget(plain(f'战斗轴   ·   @{row.author}   ·   {row.code}   ·   {place}'))
                offered = item.latest.version if item.latest else '暂无'
                versions = f'本地 {row.version}    可用 {offered}'
                if item.previous:
                    versions += '    可回退到 '+item.previous.version
                layout.addWidget(plain(versions, 'body'))
                actions = QHBoxLayout()
                actions.setSpacing(10)
                actions.addStretch()
                update = item.update and not item.notice
                for label, enabled in [('前往使用', item.name), ('更新', update),
                                       ('回退', item.name and item.previous and not item.notice), ('卸载', True)]:
                    primary = label == ('更新' if update else '前往使用')
                    if self.gallery:
                        b = self.gallery.local_button(label, primary)
                    else:
                        b = Button(label, None, 'primary' if primary else 'secondary', 'small')
                    b.setEnabled(bool(enabled))
                    b.setAccessibleName(label+' '+(item.name or row.title))
                    b.clicked.connect(lambda _=False, e=item, key=label: self.change(e, key))
                    actions.addWidget(b)
                layout.addLayout(actions)
                cards.addWidget(card)
            cards.addStretch()
            self.library.setWidget(body)

        def check_library(self, note=''):
            if self.running or manager._busy:
                return
            self.working(True, '正在检查已安装的战斗轴…')

            def done(entries):
                self.count_updates(entries)
                if self.tab == 'installed':
                    self.show_library()
                self.working(False, note)

            manager._start_job(lambda: explained(lambda: workshop_library.check(client), writing=True), done,
                               on_error=lambda reason: self.failed('无法检查已安装作品', reason), quiet=True)

        def change(self, item, action):
            if self.running or manager._busy:
                return
            if action == '前往使用':
                return self.visit(item.row.local_id)
            if item.differences and not item.original and not item.notice and not item.withdrawn:
                self.working(True, '正在核对旧版…')

                def done(checked):
                    self.working(False, '')
                    self.confirm_change(checked, action)

                return manager._start_job(lambda: explained(lambda: workshop_library.compare(client, item)), done,
                                          on_error=lambda reason: self.failed('无法核对旧版', reason), quiet=True)
            self.confirm_change(item, action)

        def confirm_change(self, item, action):
            name = item.name or item.row.title
            if action == '卸载':
                message = (f'只删除「{name}」的工坊副本和版本记录。若正在选用，卸载后会按名称选第一套普通本地轴，没有就留空。'
                           if item.name else f'找不到「{name}」的本地副本，只清除这条安装记录。')
            else:
                target = item.latest if action == '更新' else item.previous
                message = f'将「{name}」从 {item.row.version} {action}到 {target.version}。'
            confirm = action
            if item.differences:
                confirm = '留一份副本再'+action
                message += '\n\n和安装时相比，本地有这些改动\n'+item.differences
            dialog = Dialog(self, action+'战斗轴？', message, ok_text=confirm, cancel_text='取消',
                            danger=action == '卸载', width=530, scroll_message=True)
            dialog.message_label.setTextFormat(Qt.PlainText)
            accepted = dialog.exec()
            dialog.deleteLater()
            if not accepted:
                return

            def done(apply):
                try:
                    note = explained(apply, writing=True)
                except ValueError as error:
                    return self.failed('没有'+action, str(error))
                self.working(False, note)
                tab = getattr(window, 'axis_tab', None)
                if tab and tab.is_built():
                    page = tab.page()
                    current = page.names.currentText()
                    page.reload(current if current in page.options() else '')
                self.check_library(note)

            self.working(True, f'正在{action}…')
            def prepare():
                return workshop_library.prepare(client, item, action, keep=bool(item.differences))

            manager._start_job(lambda: explained(prepare), done,
                               on_error=lambda reason: self.failed('没有'+action, reason), quiet=True)

        def resizeEvent(self, event):
            super().resizeEvent(event)
            if self.gallery:
                return self.gallery.resize()
            compact = self.width() < 690
            for b, small in zip(self.header_buttons, ('导入', '分享', '管理', '登录')):
                b.setText((small if not self.user or b != self.account else '账号') if compact else b.full_text)

        def header_text(self, count):
            if self.gallery:
                return self.gallery.header(count)
            texts = ['导入 ZIP', '分享作品', f'管理已安装 ({count})', '@'+self.user if self.user else '使用 GitHub 登录']
            for b, title in zip(self.header_buttons, texts):
                b.full_text = title
                b.setToolTip(title)
                if self.width() >= 690:
                    b.setText(title)
            if self.width() < 690:
                self.account.setText('账号' if self.user else '登录')

        def local_import(self):
            if self.running or in_use():
                return self.info.setText('请等待任务和插件操作结束后再导入。')
            manage()
            manager.add_local()

        def login(self):
            if self.running or manager._busy:
                return
            if self.user:
                dialog = Dialog(self, '已登录 @'+self.user, '要退出这台电脑的工坊账号吗？', ok_text='退出登录', cancel_text='取消')
                leave = dialog.exec()
                dialog.deleteLater()
                if leave:
                    def done(_):
                        self.user = ''
                        was_installed = self.tab == 'installed'
                        self.tab = 'all'
                        if was_installed:
                            self.library_mode(False)
                        self.reset_tab()
                        self.images.clear()
                        self.working(False, '')
                        self.populate(self.bundled, '已退出')
                        self.fetch()
                    self.working(True, '正在退出…')
                    manager._start_job(client.logout, done, on_error=lambda _: done(None), quiet=True)
                return
            self.login_key, code, link = client.pairing()
            self.deadline = monotonic()+300
            if QDesktopServices.openUrl(QUrl(link)):
                if self.gallery:
                    self.gallery.pair(code)
                else:
                    self.info.setText(f'配对码  {code}  ·  在浏览器登录并核对相同的配对码，5 分钟内有效。')
                self.account.setEnabled(False)
                self.poller.start()
            else:
                self.login_key = None
                self.info.setText('浏览器未能打开，请重试。')

        def end_pair(self):
            self.poller.stop()
            self.account.setEnabled(True)
            self.login_key = None
            if self.gallery:
                self.gallery.pair('')

        def check_pair(self):
            if self.running or manager._busy:
                return
            if monotonic() > self.deadline:
                self.end_pair()
                self.info.setText('登录已超时，请重新登录。')
                return
            key = self.login_key
            def done(ok):
                if ok:
                    self.end_pair()
                    self.fetch(paired=True)
            manager._start_job(lambda: client.poll(key), done, on_error=lambda _: None, quiet=True)

        def populate(self, entries, status):
            self.items = entries
            if self.tab == 'all':
                ids = {p.id for p in entries}
                self.items += tuple(p for p in workshop.EXAMPLES if p.id not in ids)
            self.categories()
            if self.gallery:
                self.gallery.loaded()
            else:
                self.info.setText(f'{status}  ·  {len(self.items)} 件作品  ·  {WARNING}')
            self.rebuild()

        def categories(self):
            names = list(dict.fromkeys(p.category for p in self.items))
            if self.gallery:
                return self.category.fill(names)
            selected = self.category.currentData()
            self.category.blockSignals(True)
            self.category.clear()
            self.category.addItem('全部类型', '')
            for cat in names:
                self.category.addItem(cat, cat)
            self.category.setCurrentIndex(max(0, self.category.findData(selected)))
            self.category.blockSignals(False)

        def showEvent(self, event):
            nonlocal client
            if client is None:
                client = Client(previews=PREVIEWS)  # 战斗轴等纯数据格式只在这里登记（#378）
            super().showEvent(event)
            if self.state != (installed(), pending_ids()):  # 卡片很费时，装过或删过插件才重搭
                self.rebuild()
            if self.first:
                self.first = False
                QTimer.singleShot(0, self.fetch)
            elif online and not self.running and not self.login_key:
                QTimer.singleShot(0, self, self.check_library)

        def rebuild(self, *_):
            self.state = installed(), pending_ids()
            self.header_text(len(self.state[0]))
            self.ordered = sorted(self.items, key=lambda x: getattr(x, self.sort.currentData(), 0), reverse=True)
            if self.gallery:
                self.gallery.actions_by_work.clear()
            else:
                self.build_rows()
            if self.tab == 'installed':
                return self.library_mode(True)
            self.filter(offset=self.offset if self.gallery and self.gallery.sheet else 0)

        def action(self, p):
            existing, pending = self.state
            cloud = isinstance(p, Work)
            if cloud and not p.is_plugin:
                label, enabled = self.preview_action(p)
                return label, (lambda: self.preview_data(p)) if enabled else None, '最低助手版本 '+p.minimum
            if (cloud and p.id in existing and p.id not in pending
                    and client.can_update(p, existing[p.id], get_ok_import_folder())):
                return '更新', lambda: self.install(p, upgrade=True), ''
            if p.id in pending or p.id in existing:
                state = '待处理' if p.id in pending else '已安装'
                if self.gallery and pending.get(p.id) in ('pending', 'committed', 'rollback'):
                    state = '待重启'
                return state, manage, '在插件管理页查看状态、更新或删除'
            if not p.compatible or cloud and p.status != 'published':
                return '需升级助手' if not p.compatible else STATUS[p.status], None, '最低版本 v'+p.minimum
            return '安装', lambda: self.install(p), ''

        def build_rows(self):
            while self.cards.count():
                widget = self.cards.takeAt(0).widget()
                widget.hide()
                widget.deleteLater()
            self.rows = []
            self.cards_by_id = {}
            for p in self.ordered:
                cloud = isinstance(p, Work)
                card = Card()
                row = QHBoxLayout(card)
                row.setContentsMargins(15, 14, 15, 14)
                row.setSpacing(14)
                glyph = Label()
                glyph.setFixedSize(112, 72)
                glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
                glyph.setPixmap(self.images.get(p.revision) if cloud and p.revision in self.images else cover(p))
                row.addWidget(glyph)
                text = QVBoxLayout()
                text.setSpacing(5)
                text.addWidget(plain(p.name+'   v'+p.version.lstrip('v'), 'strong'))
                if cloud:
                    author = '@'+p.author+'   ·   '+p.code+'   ·   '+STATUS[p.status]
                    metrics = f'下载 {p.downloads}    赞 {p.likes}    评分 {p.rating or "—"} ({p.ratings})'
                    info = metrics+'    '+'  '.join('#'+s for s in p.tags)
                    self.cards_by_id[p.revision] = glyph
                else:
                    author = p.repo or 'OK-SP   ·   随包示例'
                    info = p.description
                text.addWidget(plain(p.category+'   ·   '+author))
                text.addWidget(plain(info))
                row.addLayout(text, 1)
                buttons = QVBoxLayout()
                label, run, tip = self.action(p)
                if label in ('安装', '更新'):
                    action = Button(label, 'download', 'primary', 'small')
                elif label in ('已安装', '待处理'):
                    action = Button(label, 'check', 'tonal', 'small')
                else:
                    action = Button(label, size='small')
                action.setEnabled(bool(run))
                if run:
                    action.clicked.connect(run)
                action.setToolTip(tip)
                action.setAccessibleName(action.text()+' '+p.name)
                buttons.addWidget(action)
                details = Button('作品详情', None, 'subtle', 'small')
                details.clicked.connect(lambda _=False, item=p: self.details(item))
                buttons.addWidget(details)
                row.addLayout(buttons)
                self.cards.addWidget(card)
                self.rows.append((p, card))

        def filter(self, *_, offset=0):
            tag = self.gallery.tag if self.gallery else self.tag.text().strip().lstrip('#')
            tag = tag.casefold()
            query, category = self.search.text(), self.category.currentData()
            matches = [p for p in self.ordered if p.matches(query, category)
                       and (not tag or tag in {t.casefold() for t in getattr(p, 'tags', ())})]
            size = self.gallery.size if self.gallery else 10
            self.offset = max(0, min(offset, ((len(matches)-1)//size)*size))
            current = matches[self.offset:self.offset+size]
            if self.gallery:
                self.gallery.display(current, len(matches))
            else:
                for p, card in self.rows:
                    card.setVisible(p in current)
                self.count.setText(f'第 {self.offset//10+1} 页  ·  共 {len(matches)} 件作品' if matches else '没有匹配的作品，请更换关键词或分类。')

            self.prev.setVisible(self.offset > 0)
            self.next.setVisible(self.offset+size < len(matches))
            self.scroll.verticalScrollBar().setValue(0)
            if any(isinstance(p, Work) and p.cover and p.revision not in self.images for p in current):
                self.load_covers(current)

        def load_covers(self, current):
            from PySide6.QtCore import QRunnable, QThreadPool, QObject, Signal
            # 封面只读，不占用原生管理器的安装队列。
            if not hasattr(self, 'covers'):
                class Signals(QObject):
                    loaded = Signal(int, bytes)
                self.covers = Signals()
                self.covers.loaded.connect(self.draw_cover)
                self.loading = set()
                self.pool = QThreadPool(self)
                self.pool.setMaxThreadCount(3)
            for p in current:
                if not isinstance(p, Work) or not p.cover or p.revision in self.images or p.revision in self.loading:
                    continue
                self.loading.add(p.revision)

                def read(item=p, signals=self.covers):
                    try:
                        data = client.cover(item)
                    except Exception:
                        data = b''
                    signals.loaded.emit(item.revision, data)
                self.pool.start(QRunnable.create(read))

        def draw_cover(self, revision, data):
            self.loading.discard(revision)
            if (len(data)<24 or not data.startswith(b'\x89PNG\r\n\x1a\n') or int.from_bytes(data[16:20],'big')>1200
                    or int.from_bytes(data[20:24],'big')>900):
                return
            image = QImage.fromData(data, 'PNG')
            if image.isNull():
                return
            size = QSize(720, 420) if self.gallery else QSize(224, 144)
            if not self.gallery or image.width() > size.width() or image.height() > size.height():
                image = image.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            pix = QPixmap.fromImage(image)
            pix.setDevicePixelRatio(2)
            self.images[revision] = pix
            if len(self.images)>64:
                self.images.pop(next(iter(self.images)))
            if self.gallery:
                self.gallery.cover_ready(revision)
            elif revision in self.cards_by_id:
                self.cards_by_id[revision].setPixmap(pix)

        def find(self):
            code = re.fullmatch(r'SP-([1-9][0-9]{0,11})', self.search.text().strip(), re.I)
            if code and not self.running and not manager._busy:
                self.working(True, '正在查找分享码…')
                def show(data):
                    self.working(False, '已找到作品')
                    self.details(data)
                manager._start_job(lambda: client.by_code(code[1]), show, on_error=lambda _: self.working(
                    False,'未找到公开作品，请检查分享码或网络。'), quiet=True)
            elif self.gallery and not code:
                self.fetch()
            else:
                self.filter()

        def preview_action(self, item):
            if not client.supports_preview(item):
                return '暂不支持', False
            if not item.compatible:
                return '需升级助手', False
            if item.status != 'published':
                return STATUS[item.status], False
            return '预览', True

        def preview_data(self, item):
            if self.running or manager._busy:
                return
            saver = SAVERS.get((item.kind, item.schema))
            if saver and self.gallery and not self.gallery.sheet:
                self.gallery.details(item)
            sheet = self.gallery and self.gallery.sheet
            self.working(True, '正在校验数据作品…')

            cells = bool(sheet) and (item.kind, item.schema) in AXES

            def read():
                return workshop_axis.read(client.data(item)) if cells else client.preview(item)

            def show(value):
                self.working(False, '' if cells else '仅预览，未应用任何设置。')
                if sheet:
                    if self.gallery and self.gallery.sheet is sheet:
                        sheet.preview(value, saver)
                    return
                if saver:
                    return self.dialog(item, value, saver)
                dialog = Dialog(self, item.name, '', ok_text='关闭', scroll_message=True)
                dialog.set_cancel_visible(False)
                dialog.message_label.setTextFormat(Qt.TextFormat.PlainText)
                dialog.message_label.setText(value)
                dialog.message_label.setVisible(True)
                dialog.exec()
                dialog.deleteLater()

            manager._start_job(lambda: explained(read, item=item), show,
                               on_error=lambda reason: self.failed('无法预览', reason), quiet=True)

        def failed(self, title, reason):
            """数据作品的预览和安装失败时，状态行留一份，再弹出提示。只写在状态行实测容易看漏（#378）。"""
            self.working(False, f'{title}：{reason}')
            show_toast(self, reason, title=title, tone='danger', duration=8000)

        def save_data(self, item, saver):
            if self.running or manager._busy:
                return self.info.setText('请等待当前操作完成后再安装。')
            _, save, go = saver
            sheet = self.gallery and self.gallery.sheet

            def store():
                payload = explained(lambda: workshop_installed.download(client, item), item=item)
                return explained(lambda: save(payload, client.origin, item), writing=True, item=item)

            def done(result):
                name, local_id = result
                note = f'已安装「{name}」，正在使用的轴没有改动。'
                self.working(False, note)
                if sheet:
                    if self.gallery and self.gallery.sheet is sheet:
                        sheet.saved(go, lambda: self.visit(local_id))
                    return
                dialog = Dialog(self, '已安装', '', ok_text=go, cancel_text='关闭')
                dialog.message_label.setTextFormat(Qt.PlainText)
                dialog.message_label.setText(note)
                dialog.message_label.show()
                dialog.accepted.connect(lambda: self.visit(local_id))
                dialog.accepted.connect(dialog.deleteLater)
                dialog.rejected.connect(dialog.deleteLater)
                dialog.open()

            self.working(True, '正在安装…')
            manager._start_job(store, done,
                               on_error=lambda reason: self.failed('没有安装', reason + '已有的轴没有改动。'),
                               quiet=True)

        def visit(self, local_id):
            try:
                tab = window.axis_tab
                page = tab.page()
                name = workshop_axis.locate(page.store, local_id)
                if not name:
                    return self.failed('无法前往打轴', '本地副本已移走，请重新安装。')
                page.view(name)
                window.switch_to(tab)
            except (AttributeError, OSError, ValueError):
                self.failed('无法前往打轴', '请检查打轴页和本地副本。')

        def details(self, item):
            if isinstance(item, Work) and (item.kind, item.schema) in SAVERS and self.preview_action(item)[1]:
                return self.preview_data(item)
            if self.gallery:
                return self.gallery.details(item)
            self.dialog(item)

        def dialog(self, item, text='', saver=None):
            cloud = isinstance(item, Work)
            title = item.name+'  v'+item.version.lstrip('v')
            if cloud:
                title = item.code+'  ·  '+title
            can_preview = False
            message = item.description
            if cloud:
                message = '@'+item.author+'  ·  '+STATUS[item.status]+'  ·  最低版本 '+item.minimum+'\n'+message
                if not item.is_plugin:
                    label, can_preview = self.preview_action(item)
                    message += f'\n格式 {item.kind} v{item.schema}  ·  {label}'
                if item.notes:
                    message += '\n\n更新说明\n'+item.notes
                if item.reason:
                    message += '\n\n审核说明\n'+item.reason
                message += '\n\nSHA-256\n'+item.sha256
            message = format_description(message)
            if saver:
                message = '<p>' + escape(text).replace('\n', '<br>') + '</p><br>' + message
            dialog = Dialog(self, title, message, ok_text=saver[0] if saver else '关闭', cancel_text='关闭',
                            width=min(580 if saver else 550, self.window().width()-32), scroll_message=True)
            dialog.set_cancel_visible(bool(saver))
            if cloud and item.status == 'published':
                line = QHBoxLayout()
                for key, label in VOTES:
                    button = Button(('取消' if getattr(item,key) else '')+label, size='small')
                    button.clicked.connect(lambda _=False, k=key: dialog._finish(False, k))
                    line.addWidget(button)
                stars = combo([('清除评分',0)]+[(f'{n} 星',n) for n in range(1,6)],'选择评分')
                stars.setCurrentIndex(item.stars)
                line.addWidget(stars)
                rate = Button('评分', size='small')
                rate.clicked.connect(lambda: dialog._finish(False, 'stars'))
                line.addWidget(rate)
                dialog.body.addLayout(line)
            if cloud:
                if can_preview and not saver:
                    dialog.add_button('preview', '预览')
                dialog.add_button('copy','复制分享码')
                dialog.add_button('web','版本与评论')
            elif item.repo:
                dialog.add_button('web','查看来源')
            chosen = dialog.exec()
            choice = dialog.choice
            dialog.deleteLater()
            if chosen and saver:
                return self.save_data(item, saver)
            self.choose(item, choice, stars.currentData() if choice == 'stars' else None)

        def choose(self, item, choice, rating=None):
            if choice == 'preview':
                self.preview_data(item)
            elif choice=='web':
                if isinstance(item, Work):
                    website('?work='+str(item.number))
                else:
                    QDesktopServices.openUrl(QUrl(item.release))
            elif choice=='copy':
                QApplication.clipboard().setText(item.code)
                self.info.setText('已复制 '+item.code)
            elif choice in ('liked', 'saved','follow','stars'):
                if not self.user:
                    self.login()
                    return
                if self.running or manager._busy:
                    return self.info.setText('请等待当前操作完成。')
                value = rating if choice=='stars' else int(not getattr(item, choice))
                self.working(True,'正在保存…')
                def done(_):
                    self.working(False, '已保存')
                    if self.gallery and self.gallery.sheet and self.gallery.sheet.stats == item:
                        self.gallery.sheet.voted(choice, value)
                    self.fetch()
                manager._start_job(lambda: client.vote(item,choice,value),done,
                                   on_error=lambda _:self.working(False,'操作失败，请重新登录或稍后重试。'),quiet=True)

        def working(self, value, text):
            self.running = value
            self.refresh.setEnabled(not value)
            self.view.setEnabled(not value)
            self.content.setEnabled(not value)
            self.library.setEnabled(not value)
            self.info.setText(text)
            if self.gallery:
                self.gallery.busy(value)

        def reset_tab(self):
            if self.gallery:
                return self.view.set_current([key for _, key in VIEWS].index(self.tab))
            self.view.blockSignals(True)
            self.view.setCurrentIndex(max(0,self.view.findData(self.tab)))
            self.view.blockSignals(False)

        def fetch(self, *_, paired=False):
            tab = VIEWS[self.view.current][1] if self.gallery else self.view.currentData()
            if self.running or manager._busy or self.login_key:
                self.reset_tab()
                return
            if tab == 'installed':
                if self.tab != tab:
                    self.catalog_tab, self.tab = self.tab, tab
                    self.library_mode(True)
                return self.check_library()
            if self.tab == 'installed':
                self.tab = self.catalog_tab
                self.library_mode(False)
            if tab!='all' and not self.user and not paired:
                if self.gallery:
                    return self.gallery.request_login()
                self.reset_tab()
                self.login()
                return
            if self.gallery:
                self.gallery.loading()
            self.working(True, '正在读取社区目录…')

            checks, problem = [], ''

            def read_catalog():
                nonlocal checks, problem
                try:
                    checks = explained(lambda: workshop_library.check(client), writing=True)
                except ValueError as error:
                    problem = str(error)
                return client.listing(tab)

            def done(data):
                self.count_updates(checks)
                entries, self.user = data
                self.tab = tab
                self.working(False, '')
                self.populate(entries, '社区目录已刷新')
                if problem:
                    self.info.setText('已安装作品检查失败，'+problem)

            def failed(_):
                self.count_updates(checks)
                self.reset_tab()
                self.working(False, '社区暂不可用，已保留当前目录。可稍后刷新。')
                if self.gallery:
                    self.gallery.offline()
            manager._start_job(read_catalog, done, on_error=failed, quiet=True)

        def install(self, item, *, upgrade=False):
            if isinstance(item, Work) and not item.is_plugin:
                return self.info.setText('该作品不能作为插件安装。')
            if self.running or in_use():
                return self.info.setText('请等待任务和插件操作结束后再安装。')
            if not manager._confirm_import():
                return
            if in_use():
                return self.info.setText('助手正忙，本次未安装。')
            if self.gallery:
                self.gallery.installing = item
            self.working(True, f'正在准备「{item.name}」…')

            def ready(package):
                self.working(False, '')
                try:
                    existing = installed()
                    if upgrade:
                        conflict = not client.can_update(item, existing.get(item.id), get_ok_import_folder())
                    else:
                        conflict = item.id in existing or (Path(get_ok_import_folder()) / item.id).exists()
                    if in_use() or item.id in pending_ids() or conflict:
                        package.close()
                        self.info.setText('助手正忙或插件状态已变化，未覆盖已有内容。')
                        self.rebuild()
                        return
                    self.info.setText('请在「插件」页查看安装结果。')
                    manage()
                    manager._install_prepared(package)
                except Exception:
                    package.close()
                    raise

            operation = client.prepare if isinstance(item, Work) else workshop.prepare
            manager._start_job(lambda: operation(item), ready, on_error=lambda _: self.working(
                False, '安装前检查失败。请核对网络、插件来源与目录版本，现有插件保持不变。'), quiet=True)

    return Workshop()
