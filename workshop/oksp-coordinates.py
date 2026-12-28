"""可独立安装的 Qt 示例。仅用于无黑边的 16:9 客户区，不操作窗口。"""
from PySide6.QtWidgets import QFormLayout, QSpinBox, QVBoxLayout, QWidget
from ok.ui.qt.kit import ComboBox, Label, theme


class Page(QWidget):
    name = '窗口坐标换算'
    icon = 'scan'

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 20, 28, 20)
        layout.setSpacing(16)
        layout.addWidget(Label(self.name, 'display'))
        layout.addWidget(Label('用无黑边的游戏客户区，按左上角为原点换算像素坐标。不会截图或移动鼠标。', 'secondary', word_wrap=True))
        form = QFormLayout()
        layout.addLayout(form)
        size = ComboBox()
        for width, height in [(1280, 720), (1600, 900), (1920, 1080), (2560, 1440), (3840, 2160)]:
            size.addItem(f'{width} × {height}', (width, height))
        size.setCurrentIndex(3)
        form.addRow('目标窗口', size)
        x, y = QSpinBox(), QSpinBox()
        for label, box, extent in [('基准横坐标 X', x, 1920), ('基准纵坐标 Y', y, 1080)]:
            box.setRange(0, extent - 1)
            box.setValue(extent // 2)
            form.addRow(label, box)
        result = Label('', 'title')
        layout.addWidget(result)
        layout.addStretch()

        def update_result():
            w, h = size.currentData()
            target = min(w - 1, round(x.value()*w/1920)), min(h - 1, round(y.value()*h/1080))
            result.setText(f'目标位置  {target[0]}, {target[1]}')

        size.currentIndexChanged.connect(update_result)
        x.valueChanged.connect(update_result)
        y.valueChanged.connect(update_result)
        theme.install(self)
        update_result()
