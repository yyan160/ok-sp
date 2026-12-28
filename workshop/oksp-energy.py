"""可独立安装的 Qt 示例。全程只计算用户输入的数据。"""
from PySide6.QtWidgets import QFormLayout, QSpinBox, QVBoxLayout, QWidget
from ok.ui.qt.kit import Label, theme


class Page(QWidget):
    name = '历练精力计算器'
    icon = 'bolt'

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 20, 28, 20)
        layout.setSpacing(16)
        layout.addWidget(Label(self.name, 'display'))
        layout.addWidget(Label('按单倍 30、双倍 60 精力计算。只做试算，不读取游戏，也不会使用稳定剂。', 'secondary', word_wrap=True))
        form = QFormLayout()
        layout.addLayout(form)
        current, reserve = QSpinBox(), QSpinBox()
        result = Label('', 'title', word_wrap=True)
        layout.addWidget(result)
        layout.addStretch()

        def update_result():
            available = max(0, current.value() - reserve.value())
            result.setText(f'可用 {available} 精力，单倍可领 {available // 30} 场，双倍可领 {available // 60} 场。')

        for label, box, number in [('当前精力', current, 180), ('预留精力', reserve, 0)]:
            box.setRange(0, 9999)
            box.setValue(number)
            box.valueChanged.connect(update_result)
            form.addRow(label, box)
        theme.install(self)
        update_result()
