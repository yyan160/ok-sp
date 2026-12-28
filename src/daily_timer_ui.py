"""两套一键日常界面共用同一个定时设置窗口。"""
from src import daily_timer as timer


def show_settings(parent):
    from PySide6.QtCore import QTime, QTimer, Qt
    from PySide6.QtWidgets import QHBoxLayout, QTimeEdit
    from ok.ui.qt.kit import Button, Dialog, Label, Switch

    dialog = Dialog(parent, '一键日常 · 定时开始', ok_text='完成', width=460)
    dialog.set_cancel_visible(False)
    switch = Switch()
    switch.setAccessibleName('每天定时开始')
    clock = QTimeEdit(QTime(5, 30))
    clock.setDisplayFormat('HH:mm')
    clock.setAccessibleName('每天开始时间')
    clock.setMinimumSize(96, 32)
    clock.setAlignment(Qt.AlignCenter)
    line = QHBoxLayout()
    line.addWidget(Label('每天定时开始', 'strong'))
    line.addWidget(switch)
    line.addStretch()
    line.addWidget(clock)
    dialog.body.addLayout(line)
    status = Label('', 'strong', word_wrap=True)
    dialog.body.addWidget(status)
    fix = Button('重新设置', size='small')
    fix.hide()
    dialog.body.addWidget(fix)
    for text in ('电脑要开机，当前 Windows 用户要保持登录。', '锁屏时无法操作游戏。', '请先手动登录一次游戏。',
                 '沿用当前日常设置。有人操作、正在战斗或任务占用时跳过。', timer.last_message()):
        if text:
            dialog.body.addWidget(Label(text, 'secondary', word_wrap=True))

    delay = QTimer(dialog, interval=800, singleShot=True)

    def display(state):
        status.setText(state.text)
        switch.setChecked(bool(state.at))
        switch.setEnabled(not state.error)
        if state.at:
            clock.setTime(QTime.fromString(state.at, 'HH:mm'))
        delay.stop()
        clock.setEnabled(not state.error and not state.repair)
        fix.setText('刷新' if state.error else '重新设置')
        fix.setVisible(state.repair or state.error)
        fix.setEnabled(True)
        dialog.ok_button.setEnabled(True)
        dialog._fit()

    def send(action):
        delay.stop()
        status.setText('正在核对 Windows 计划…')
        for control in (switch, clock, fix, dialog.ok_button):
            control.setEnabled(False)
        timer.run_request(dialog, action, clock.time().toString('HH:mm'), display)

    def changed():
        if switch.isChecked() and clock.isEnabled():
            dialog.ok_button.setEnabled(False)
            delay.start()

    clock.timeChanged.connect(changed)
    delay.timeout.connect(lambda: send('change'))
    switch.clicked.connect(lambda on: send('create' if on else 'remove'))
    fix.clicked.connect(lambda: send('repair' if switch.isChecked() else 'read'))
    dialog.validate = lambda: dialog.ok_button.isEnabled()
    dialog.accepted.connect(dialog.deleteLater)
    dialog.open()
    send('read')
    return dialog
