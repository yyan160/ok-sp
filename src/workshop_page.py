"""OK-SP 创意工坊。仅主动安装时才把包交给 ok-script。"""
from pathlib import Path
from time import monotonic

from src import workshop
from src.workshop_cloud import Client, Work

TITLE = '创意工坊'
STATUS = {'published': '已发布', 'pending': '待审核', 'rejected': '已退回', 'withdrawn': '已下架'}


def add_workshop(window):
    from ok.ui.qt.shell.lazy_page import LazyPage
    page = LazyPage(lambda: build_page(window, online=True))
    page.setObjectName('ok_sp_workshop')
    window.workshop_tab = page
    window.add_page(page, 'grid', TITLE, 'run')


def build_page(window, *, online=False, client=None):
    from PySide6.QtCore import Qt, QUrl, QTimer, QSize
    from PySide6.QtGui import QDesktopServices, QImage, QPainter, QPixmap, QLinearGradient, QColor
    from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLineEdit, QScrollArea,
                                   QSizePolicy, QVBoxLayout, QWidget)
    from ok import og
    from ok.core.plugin_staging import pending_plugin_changes
    from ok.core.script_packager import get_ok_import_folder, scan_import_folders
    from ok.ui.qt.kit import Button, Card, ComboBox, Dialog, Label, icon, theme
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
        return {key.casefold() for key in pending_plugin_changes()}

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
            self.first = online
            self.tab = 'all'
            self.poller = QTimer(self)
            self.poller.setInterval(3500)
            self.poller.timeout.connect(self.check_pair)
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
            self.view = combo([('浏览作品', 'all'), ('我的投稿', 'mine'), ('我的收藏', 'saved'),
                               ('我的订阅', 'follow')], '浏览范围')
            self.view.currentIndexChanged.connect(self.fetch)
            self.category = combo([], '作品分类')
            self.category.setMaximumWidth(150)
            self.category.currentIndexChanged.connect(self.filter)
            self.sort = combo([('最近更新', 'updated'), ('下载最多', 'downloads'),
                               ('点赞最多', 'likes'), ('评分最高', 'rating')], '排序')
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
            self.info = plain('')
            outer.addWidget(self.info)
            self.scroll = QScrollArea()
            self.scroll.setFrameShape(QFrame.Shape.NoFrame)
            self.scroll.setWidgetResizable(True)
            self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            outer.addWidget(self.scroll, 1)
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
            theme.install(self)
            try:
                bundled = workshop.parse_catalog((workshop.ROOT / 'catalog.json').read_bytes())
            except (OSError, ValueError, RecursionError):
                bundled = ()
            self.bundled = bundled
            self.populate(bundled, '随包目录')

        def resizeEvent(self, event):
            super().resizeEvent(event)
            compact = self.width() < 690
            for b, small in zip(self.header_buttons, ('导入', '分享', '管理', '登录')):
                b.setText((small if not self.user or b != self.account else '账号') if compact else b.full_text)

        def header_text(self):
            texts = ['导入 ZIP', '分享作品', f'管理已安装 ({len(installed())})', '@'+self.user if self.user else '使用 GitHub 登录']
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
                        self.view.blockSignals(True)
                        self.view.setCurrentIndex(0)
                        self.view.blockSignals(False)
                        self.tab = 'all'
                        self.images.clear()
                        self.working(False, '')
                        self.populate(self.bundled, '已退出')
                        self.fetch()
                    self.working(True, '正在退出…')
                    manager._start_job(client.logout, done, on_error=lambda _: done(None), quiet=True)
                return
            self.login_key, code, link = client.pairing()
            self.deadline = monotonic()+300
            self.info.setText(f'配对码  {code}  ·  在浏览器登录并核对相同的配对码，5 分钟内有效。')
            if QDesktopServices.openUrl(QUrl(link)):
                self.account.setEnabled(False)
                self.poller.start()
            else:
                self.login_key = None
                self.info.setText('浏览器未能打开，请重试。')

        def check_pair(self):
            if self.running or manager._busy:
                return
            if monotonic() > self.deadline:
                self.poller.stop()
                self.account.setEnabled(True)
                self.login_key = None
                self.info.setText('登录已超时，请重新登录。')
                return
            key = self.login_key
            def done(ok):
                if ok:
                    self.poller.stop()
                    self.login_key = None
                    self.account.setEnabled(True)
                    self.fetch()
            manager._start_job(lambda: client.poll(key), done, on_error=lambda _: None, quiet=True)

        def populate(self, entries, status):
            self.items = entries
            if self.tab == 'all':
                ids = {p.id for p in entries}
                self.items += tuple(p for p in workshop.EXAMPLES if p.id not in ids)
            selected = self.category.currentData()
            self.category.blockSignals(True)
            self.category.clear()
            self.category.addItem('全部类型', '')
            for cat in dict.fromkeys(p.category for p in self.items):
                self.category.addItem(cat, cat)
            self.category.setCurrentIndex(max(0, self.category.findData(selected)))
            self.category.blockSignals(False)
            self.info.setText(f'{status}  ·  {len(self.items)} 件作品  ·  插件可运行代码，请核对来源。')
            self.rebuild()

        def showEvent(self, event):
            nonlocal client
            if client is None:
                client = Client()
            super().showEvent(event)
            if self.state != (installed(), pending_ids()):  # 卡片很费时，装过或删过插件才重搭
                self.rebuild()
            if self.first:
                self.first = False
                QTimer.singleShot(0, self.fetch)

        def rebuild(self, *_):
            self.header_text()
            while self.cards.count():
                widget = self.cards.takeAt(0).widget()
                widget.hide()
                widget.deleteLater()
            self.rows = []
            self.cards_by_id = {}
            existing, pending = self.state = installed(), pending_ids()
            for p in sorted(self.items, key=lambda x: getattr(x, self.sort.currentData(), 0), reverse=True):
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
                if cloud and not p.is_plugin:
                    label, enabled = self.preview_action(p)
                    action = Button(label, size='small')
                    action.setEnabled(enabled)
                    action.clicked.connect(lambda _=False, item=p: self.preview_data(item))
                elif (cloud and p.id in existing and p.id not in pending
                        and client.can_update(p, existing[p.id], get_ok_import_folder())):
                    action = Button('更新', 'download', 'primary', 'small')
                    action.clicked.connect(lambda _=False, item=p: self.install(item, upgrade=True))
                elif p.id in pending or p.id in existing:
                    state = '待处理' if p.id in pending else '已安装'
                    action = Button(state, 'check', 'tonal', 'small')
                    action.clicked.connect(manage)
                    action.setToolTip('在插件管理页查看状态、更新或删除')
                elif not p.compatible or cloud and p.status != 'published':
                    action = Button('需升级助手' if not p.compatible else STATUS[p.status], size='small')
                    action.setEnabled(False)
                    action.setToolTip('最低版本 v'+p.minimum)
                else:
                    action = Button('安装', 'download', 'primary', 'small')
                    action.clicked.connect(lambda _=False, item=p: self.install(item))
                action.setAccessibleName(action.text()+' '+p.name)
                buttons.addWidget(action)
                details = Button('作品详情', None, 'subtle', 'small')
                details.clicked.connect(lambda _=False, item=p: self.details(item))
                buttons.addWidget(details)
                row.addLayout(buttons)
                self.cards.addWidget(card)
                self.rows.append((p, card))
            self.filter()

        def filter(self, *_, offset=0):
            tag = self.tag.text().strip().lstrip('#').casefold()
            matches = [p for p, _ in self.rows if p.matches(self.search.text(), self.category.currentData())
                       and (not tag or tag in {t.casefold() for t in getattr(p, 'tags', ())})]
            self.offset = max(0, min(offset, ((len(matches)-1)//10)*10))
            current = matches[self.offset:self.offset+10]
            for p, card in self.rows:
                card.setVisible(p in current)
            self.prev.setVisible(self.offset > 0)
            self.next.setVisible(self.offset+10 < len(matches))
            self.count.setText(f'第 {self.offset//10+1} 页  ·  共 {len(matches)} 件作品' if matches else '没有匹配的作品，请更换关键词或分类。')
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
            pix = QPixmap.fromImage(image.scaled(QSize(224,144), Qt.AspectRatioMode.KeepAspectRatio,
                                                Qt.TransformationMode.SmoothTransformation))
            pix.setDevicePixelRatio(2)
            self.images[revision] = pix
            if len(self.images)>64:
                self.images.pop(next(iter(self.images)))
            if revision in self.cards_by_id:
                self.cards_by_id[revision].setPixmap(pix)

        def find(self):
            import re
            code = re.fullmatch(r'SP-([1-9][0-9]{0,11})', self.search.text().strip(), re.I)
            if code and not self.running and not manager._busy:
                self.working(True, '正在查找分享码…')
                def show(data):
                    self.working(False, '已找到作品')
                    self.details(data)
                manager._start_job(lambda: client.by_code(code[1]), show, on_error=lambda _: self.working(
                    False,'未找到公开作品，请检查分享码或网络。'), quiet=True)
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
            self.working(True, '正在校验数据作品…')

            def show(text):
                self.working(False, '仅预览，未应用任何设置。')
                dialog = Dialog(self, item.name, '', ok_text='关闭', scroll_message=True)
                dialog.message_label.setTextFormat(Qt.TextFormat.PlainText)
                dialog.message_label.setText(text)
                dialog.message_label.setVisible(True)
                dialog.set_cancel_visible(False)
                dialog.exec()
                dialog.deleteLater()

            manager._start_job(lambda: client.preview(item), show, on_error=lambda _: self.working(
                False, '无法预览，请检查网络、作品格式和摘要。'), quiet=True)

        def details(self, item):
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
            dialog = Dialog(self, title, message, ok_text='关闭', width=min(550,self.window().width()-32),scroll_message=True)
            dialog.set_cancel_visible(False)
            if cloud and item.status == 'published':
                line = QHBoxLayout()
                for key, label in [('liked','点赞'),('saved','收藏'),('follow','订阅')]:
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
                if can_preview:
                    dialog.add_button('preview', '预览')
                dialog.add_button('copy','复制分享码')
                dialog.add_button('web','版本与评论')
            elif item.repo:
                dialog.add_button('web','查看来源')
            dialog.exec()
            choice = dialog.choice
            dialog.deleteLater()
            if choice == 'preview':
                self.preview_data(item)
            elif choice=='web':
                if cloud:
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
                value = stars.currentData() if choice=='stars' else int(not getattr(item, choice))
                self.working(True,'正在保存…')
                def done(_):
                    self.working(False, '已保存')
                    self.fetch()
                manager._start_job(lambda: client.vote(item,choice,value),done,
                                   on_error=lambda _:self.working(False,'操作失败，请重新登录或稍后重试。'),quiet=True)

        def working(self, value, text):
            self.running = value
            self.refresh.setEnabled(not value)
            self.view.setEnabled(not value)
            self.content.setEnabled(not value)
            self.info.setText(text)

        def reset_tab(self):
            self.view.blockSignals(True)
            self.view.setCurrentIndex(max(0,self.view.findData(self.tab)))
            self.view.blockSignals(False)

        def fetch(self, *_):
            tab = self.view.currentData()
            if self.running or manager._busy or self.login_key:
                self.reset_tab()
                return
            if tab!='all' and not self.user:
                self.reset_tab()
                self.login()
                return
            self.working(True, '正在读取社区目录…')

            def done(data):
                entries, self.user = data
                self.tab = tab
                self.working(False, '')
                self.populate(entries, '社区目录已刷新')

            def failed(_):
                self.reset_tab()
                self.working(False, '社区暂不可用，已保留当前目录。可稍后刷新。')
            manager._start_job(lambda: client.listing(tab), done, on_error=failed, quiet=True)

        def install(self, item, *, upgrade=False):
            if isinstance(item, Work) and not item.is_plugin:
                return self.info.setText('该作品不能作为插件安装。')
            if self.running or in_use():
                return self.info.setText('请等待任务和插件操作结束后再安装。')
            if not manager._confirm_import():
                return
            if in_use():
                return self.info.setText('助手正忙，本次未安装。')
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
