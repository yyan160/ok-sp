"""打轴页的投稿预览。文件由玩家在网页选择，助手不上传。"""
from pathlib import Path

from src import workshop_axis, workshop_installed
from src.daily_flow.axis import check
from src.workshop_cloud import Client


def preview(dialog, axis):
    from PySide6.QtCore import Qt
    dialog.message_label.setTextFormat(Qt.PlainText)
    dialog.message_label.setText(workshop_axis.public_text(axis))
    dialog.message_label.show()


def share(parent, axis):
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QFileDialog
    from ok.ui.qt.kit import Dialog, show_toast

    if not axis or check(axis):
        return show_toast(parent, '请先把轴编完整。', tone='warning')
    try:
        content = workshop_axis.export(axis)
        url = Client().origin + '/?share=1'
    except ValueError as error:
        return show_toast(parent, str(error), title='暂时不能分享', tone='warning')
    dialog = Dialog(parent, '分享到工坊', '', ok_text='保存文件并打开投稿页', cancel_text='取消',
                    width=580, scroll_message=True)
    preview(dialog, axis)
    chosen = dialog.exec()
    dialog.deleteLater()
    if not chosen:
        return
    filename, _ = QFileDialog.getSaveFileName(parent, '保存战斗轴', axis.name+'.json', '战斗轴 (*.json)')
    if not filename:
        return
    path = Path(filename)
    try:
        workshop_installed.write(path, content)
    except OSError:
        return show_toast(parent, '没能保存，请检查磁盘空间或换个文件夹。', tone='danger')
    opened = QDesktopServices.openUrl(QUrl(url))
    note = '' if opened else '浏览器没能打开，请从工坊点「分享作品」。'
    show_toast(parent, note+f'投稿页支持战斗轴后，请在那里选择「{path.name}」。', duration=10000)
