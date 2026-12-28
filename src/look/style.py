"""四套颜色的名字和数值，以及框架控件的样式。取颜色一律用 theme.color('名字')。"""
from src.look import glass

_NIGHT = dict(
    text='#f5f2eb', text_secondary='#c5ccdc', text_tertiary='#adb5c8', text_disabled='#8f97aa',
    link='#f0cd90', success='#9fd9b4', warning='#f0cd90', danger='#ffb0a6', accent_fixed='#e6c283',
    pill='#fbf8f1', pill_end='#e9e4d8', ink='#15181f', go='#f6dfae', go_end='#e3bd7b', on_go='#221a0c',
    live='#f0cd90', live_soft='rgba(240,205,144,40)', ok_soft='rgba(159,217,180,40)', bad_soft='rgba(244,161,150,40)',
    tile='rgba(255,255,255,33)', high='rgba(255,255,255,31)', hair='rgba(255,255,255,31)', edge='rgba(255,255,255,56)',
    track='rgba(255,255,255,31)', track_on='#e6c283', knob='#fdfbf6', well='rgba(255,255,255,13)',
    control='rgba(255,255,255,26)', control_hover='rgba(255,255,255,41)', control_pressed='rgba(255,255,255,18)',
    border='rgba(255,255,255,26)', border_strong='rgba(255,255,255,41)', separator='rgba(255,255,255,26)',
    switch_off='rgba(255,255,255,92)', scrim='rgba(0,0,0,150)', shade='rgba(0,0,0,90)')
_DAY = dict(
    text='#171a24', text_secondary='#3d445a', text_tertiary='#485067', text_disabled='#666e85',
    link='#3f48b4', success='#1d6943', warning='#8a4306', danger='#a93227', accent_fixed='#4f5dc4',
    pill='#23262f', pill_end='#14161c', ink='#ffffff', go='#5a68cf', go_end='#4553b6', on_go='#ffffff',
    live='#3f48b4', live_soft='rgba(79,93,196,33)', ok_soft='rgba(52,160,104,36)', bad_soft='rgba(214,84,70,31)',
    tile='rgba(40,52,100,23)', high='rgba(255,255,255,219)', hair='rgba(52,62,112,33)', edge='rgba(52,62,112,56)',
    track='rgba(40,48,90,41)', track_on='#4f5dc4', knob='#ffffff', well='rgba(255,255,255,178)',
    control='rgba(255,255,255,219)', control_hover='#ffffff', control_pressed='rgba(226,230,243,230)',
    border='rgba(52,62,112,28)', border_strong='rgba(52,62,112,43)', separator='rgba(52,62,112,28)',
    switch_off='rgba(52,62,112,120)', scrim='rgba(40,48,86,92)', shade='rgba(60,70,130,46)')
TOKENS = {
    (glass.PLAIN, True): dict(_NIGHT, window='#000000', surface='#17181d', surface_alt='#22242b',
                              menu='rgba(30,32,40,184)'),
    (glass.PLAIN, False): dict(_DAY, window='#ffffff', surface='#f4f5fa', surface_alt='#fbfcff',
                               menu='rgba(244,246,251,204)'),
    (glass.BLEND, True): dict(_NIGHT, window='#0a1731', surface='#17294a', surface_alt='#20365c',
                              text_secondary='#d3d9e6', text_tertiary='#c3cad9', danger='#ffbab1',
                              well='rgba(255,255,255,18)', menu='rgba(17,22,36,107)'),
    (glass.BLEND, False): dict(_DAY, window='#d3e2f6', surface='#eef4fd', surface_alt='#f7faff',
                               tile='rgba(58,70,140,31)', high='rgba(255,255,255,128)', well='rgba(255,255,255,107)',
                               control='rgba(255,255,255,140)', menu='rgba(248,250,255,117)')}

TITLE = '"Noto Serif SC", "Source Han Serif SC", "Microsoft YaHei UI"'

STYLE = """
QWidget#kitTitleBar, QWidget#kitTitleBar[fused="true"], RunBar {{ background: transparent; border: none; }}
QLabel#brand {{ font-size: 15px; font-weight: 600; }}
QLabel#titleBadge {{ color: {text_secondary}; border: none; padding: 0; font-size: 12px; }}
ConnectionPill, ConnectionPill:hover, ConnectionPill[open="true"], Button#launch, Button#launch:hover, Button#live,
Button#live:hover {{ background: transparent; border: none; border-radius: 17px; }}
Button#launch QLabel#buttonText {{ font-size: 13px; font-weight: 600; }}
Button#live QLabel, Button#live QLabel[role="mono"], Button#live QLabel[role="strong"] {{
    color: {live}; font-size: 13px; font-weight: 600; font-family: {font};
}}

QLabel[role="display"] {{ font-family: %(title)s; font-weight: 900; font-size: 28px; }}
QLabel[role="title"] {{ font-size: 19px; }}
QLabel[role="secondary"] {{ font-size: 13px; }}
QLabel[role="caption"] {{ font-size: 12px; }}
QLabel[role="section"] {{ font-size: 12.5px; font-weight: 500; letter-spacing: 0; color: {text_secondary}; }}
QLabel[role="kbd"], QLabel[role="chip"] {{ background: {tile}; border: none; border-radius: 9px; padding: 1px 9px; }}
Pill {{ border-radius: 10px; padding: 2px 10px; }}

Card, Card[look="inset"] {{ background: {well}; border: 1px solid {hair}; border-radius: 24px; }}
Card Card, Card Card[look="inset"] {{ border-radius: 18px; }}
SettingRow[first="false"] {{ border-top: 1px solid {border}; }}
OptionCard {{ border: 1px solid {hair}; border-radius: 18px; }}
QFrame#noticeBanner, QLabel#errorBanner {{ border-radius: 18px; }}
DialogPanel, Popover, QFrame#loadingPanel {{ background: {surface_alt}; border: 1px solid {edge}; border-radius: 26px; }}
Popover[glass="true"] {{ background: transparent; border-color: transparent; }}
Toast {{ background: {surface_alt}; border: 1px solid {edge}; border-radius: 20px; }}

Button {{ background: {control}; border: 1px solid {hair}; border-radius: 17px; }}
Button[short="true"] {{ border-radius: 14px; }}
Button:hover {{ background: {control_hover}; }}
Button:pressed {{ background: {control_pressed}; }}
Button:disabled {{ background: transparent; border-color: {hair}; }}
Button[variant="primary"] {{ border: none;
    background: qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 {go},stop:1 {go_end}); }}
Button[variant="primary"]:hover {{ border: none; background: {go}; }}
Button[variant="primary"]:pressed {{ border: none; background: {go_end}; }}
Button[variant="primary"]:disabled {{ background: {tile}; border: none; }}
Button[variant="primary"] QLabel#buttonText {{ color: {on_go}; }}
Button[variant="primary"] QLabel#buttonText:disabled {{ color: {text_disabled}; }}
Button[variant="primary"] QLabel[role="kbd"] {{ color: {on_go}; }}
Button[variant="tonal"] {{ background: {live_soft}; border-color: transparent; }}
Button[variant="tonal"]:hover {{ background: {tile}; }}
Button[variant="subtle"] {{ background: transparent; border-color: transparent; }}
Button[variant="subtle"]:hover {{ background: {tile}; }}
Button[variant="danger"] {{ background: {bad_soft}; border-color: transparent; }}
Button:checked {{ background: {live_soft}; border-color: transparent; }}

TabStrip, TabStrip[look="pill"] {{ background: {tile}; border: none; border-radius: 18px; }}
TabStrip[look="underline"] {{ background: transparent; border: none; }}
QFrame#tabSeparator {{ background: transparent; }}
TabItem, TabItem:hover {{ background: transparent; border: none; border-radius: 15px; }}
TabItem QLabel#tabText {{ font-size: 13px; }}
TabStrip[look="pill"] TabItem QLabel#tabText[selected="true"] {{ color: {ink}; }}
TabStrip[look="pill"] TabItem QLabel#tabCount {{ background: transparent; border-radius: 8px; }}
TabStrip[look="pill"] TabItem QLabel#tabCount[selected="true"] {{ color: {ink}; background: transparent; }}

QComboBox, QLineEdit, QAbstractSpinBox, NumberBox, QTextEdit, QPlainTextEdit {{
    background: {control}; border: 1px solid {hair}; border-radius: 17px; selection-color: {on_go};
}}
QTextEdit, QPlainTextEdit {{ border-radius: 20px; padding: 10px 12px; }}
QLineEdit, QTextEdit, QPlainTextEdit {{ placeholder-text-color: {text_tertiary}; }}
QLineEdit, QAbstractSpinBox {{ padding-left: 14px; }}
QLineEdit:focus, QAbstractSpinBox:focus, QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QComboBox:on {{
    border-color: {track_on};
}}
NumberBox QAbstractSpinBox {{ border: none; background: transparent; }}
NumberBox Button#numberMinus, NumberBox Button#numberPlus {{ border: none; border-radius: 16px; background: transparent; }}
NumberBox Button#numberMinus:hover, NumberBox Button#numberPlus:hover {{ background: {tile}; }}
QComboBox {{ padding-left: 16px; }}
QComboBox:hover {{ background: {control_hover}; border-color: {edge}; }}
QComboBox QAbstractItemView, QListView#comboPopupList {{
    background: {surface_alt}; border: 1px solid {edge}; border-radius: 20px; padding: 5px;
    selection-background-color: {tile}; selection-color: {text};
}}
QComboBox QAbstractItemView::item {{ border-radius: 14px; padding: 0 12px; }}
QListView#comboPopupList {{ padding: 4px 0; }}
QListView#comboPopupList::item {{ border-radius: 14px; padding: 0 12px; margin: 1px 5px; min-height: 32px; }}
QListView#comboPopupList::item:hover {{ background: {tile}; }}
QListView#comboPopupList::item:selected {{ background: {tile}; font-weight: 600; }}

QCheckBox::indicator, QRadioButton::indicator {{ width: 18px; height: 18px; border: 1px solid {switch_off}; background: {control}; }}
QCheckBox::indicator {{ border-radius: 7px; }}
QCheckBox::indicator:checked {{ background: {track_on}; border-color: {track_on}; image: url("{check_ink}"); }}
QProgressBar {{ background: {track}; }}
QProgressBar::chunk {{ background: {track_on}; }}

QAbstractItemView {{ background: {well}; border: 1px solid {hair}; border-radius: 22px;
    selection-background-color: {tile}; alternate-background-color: transparent; }}
QHeaderView, QHeaderView::section {{ background: transparent; border: none; font-weight: 500; }}
QPlainTextEdit#logView, QListWidget#shotList {{ background: {well}; border: 1px solid {hair}; border-radius: 24px; }}
QPlainTextEdit#logView {{ padding: 14px 8px 14px 16px; }}
QListWidget#shotList {{ padding: 8px; }}
QListWidget#shotList::item, QListWidget#featureList::item {{ border-radius: 14px; padding: 6px 12px; }}
QListWidget#shotList::item:hover, QListWidget#featureList::item:hover {{ background: {tile}; }}
QListWidget#shotList::item:selected, QListWidget#featureList::item:selected {{ background: {tile}; color: {text}; }}
QListWidget#shotList[glide="true"]::item:selected {{ background: transparent; }}

QMenu {{ background: {surface_alt}; border: 1px solid {edge}; border-radius: 20px; padding: 6px; }}
QMenu::item {{ border-radius: 14px; padding: 9px 22px 9px 16px; }}
QMenu::item:selected {{ background: {tile}; }}
QToolTip {{ background: {surface_alt}; border: 1px solid {edge}; border-radius: 12px; padding: 6px 11px; }}

QScrollBar:vertical {{ width: 9px; margin: 6px 0; }}
QScrollBar:horizontal {{ height: 9px; margin: 0 6px; }}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{ background: transparent; border-radius: 2px; }}
QScrollBar[active="true"]::handle:vertical, QScrollBar[active="true"]::handle:horizontal,
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {{ background: {switch_off}; }}
""" % {'title': TITLE}

_before = {}


def tables():
    from ok.ui.qt.kit.theme import DARK_TOKENS, LIGHT_TOKENS
    return (DARK_TOKENS, True), (LIGHT_TOKENS, False)


def fill():
    """把当前底色的两套（深、浅）颜色写进框架的颜色表。"""
    from ok.ui.qt.kit.icons import icon_file
    for table, night in tables():
        _before.setdefault(night, dict(table))
        colors = TOKENS[glass.state['set'], night]
        table.update(colors, sidebar=colors['window'])
        table['check_ink'] = icon_file('check', colors['on_go'], 2.8)


def restore():
    """接不上时把框架的颜色表还原。"""
    for table, night in tables():
        if night in _before:
            table.clear()
            table.update(_before.pop(night))


def load():
    """读上次选的底色。"""
    from ok.util.config import Config
    saved = Config('look', {'background': glass.PLAIN})
    glass.state['saved'] = saved
    glass.state['set'] = saved['background'] if saved['background'] in (glass.PLAIN, glass.BLEND) else glass.PLAIN


def choose(name, night):
    """换成四套里的一套并保存。深浅存在框架自己的设置里，底色存在 configs/look.json。"""
    from ok.ui.qt.common.config import cfg
    from ok.ui.qt.kit import theme
    glass.state['set'] = name
    saved = glass.state.get('saved')
    if saved is not None and saved['background'] != name:
        saved['background'] = name
    fill()
    mode, was = 'dark' if night else 'light', theme.mode
    held = vars(theme).get('_refresh')
    theme._refresh = lambda: None  # 框架一次换色会重刷三遍，攒到最后只刷一遍
    try:
        cfg.set_theme_mode(mode)
        if theme.mode.value != mode:  # 没有主窗口在听（例如测试）时直接设
            theme.set_theme(type(was)(mode))
    finally:
        del theme._refresh
        if held:
            theme._refresh = held
    theme._refresh()


def lazily(_):
    """换色时先刷看得见的；藏着的页面空下来一个一个刷，提前翻到就当场刷。"""
    from PySide6.QtCore import QEvent, QObject, QTimer
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid

    from ok.ui.qt.kit import theme
    from src.look.motion import clock

    class Later(QObject):
        def __init__(self):
            super().__init__()
            self.wait, self.timer = [], QTimer(self, interval=60)
            self.timer.timeout.connect(self.step)

        def put(self, roots):
            for root in self.wait:
                if isValid(root):
                    root.removeEventFilter(self)
            self.wait = roots
            for root in roots:
                root.installEventFilter(self)
            self.timer.start() if roots else self.timer.stop()

        def do(self, root):
            self.wait = [w for w in self.wait if w is not root]
            if isValid(root):
                root.removeEventFilter(self)
                theme._apply(root)
            if not self.wait:
                self.timer.stop()

        def step(self):
            if self.wait and not clock.moving and QApplication.mouseButtons().value == 0:
                self.do(self.wait[0])

        def eventFilter(self, obj, event):
            if event.type() == QEvent.Show and any(w is obj for w in self.wait):
                self.do(obj)
            return False

    later = Later()

    def refresh():
        theme._roots = theme._live_roots()
        hidden = []
        for ref in theme._roots:
            root = ref()
            theme._apply(root) if root.isVisible() else hidden.append(root)
        theme.changed.emit()
        later.put(hidden)

    refresh.later = later
    return refresh


def current():
    return glass.state['set'], glass.dark()
