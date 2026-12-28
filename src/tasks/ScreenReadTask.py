from ok import BaseTask, og
from ok.ui.qt.kit import icon
from ok.util.blur import apply_blur_areas, get_blur_algorithm
from src.vision import recognized_text


class ScreenReadTask(BaseTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = icon('scan')
        self.name = '当前画面 OCR（只读）'
        self.description = '识别整个窗口的文字，结果可选中复制。'
        self.default_config.update({'最低置信度（%）': 60, '同时预览截图': True})
        self.config_type['最低置信度（%）'] = {'min': 1, 'max': 100}

    def validate_config(self, key, value):
        if key == '最低置信度（%）' and not 1 <= value <= 100:
            return '置信度应在 1 到 100 之间'

    def run(self):
        frame = self.next_frame()
        if frame is None or not frame.size:
            self.log_error('没有收到画面，请检查绑定、窗口状态和截图方式。')
            return
        # 诊断预览和整屏 OCR 都可能展示/复制 UID：先对副本应用框架原生模糊。
        # 不修改原始识别帧，其他任务的识别不受影响。
        view = apply_blur_areas(frame, og.config.get('blur_area'),
                                get_blur_algorithm(getattr(og, 'global_config', None)))
        threshold = self.config['最低置信度（%）'] / 100
        texts = recognized_text(self.ocr(frame=view, threshold=threshold,
                                         log=False, screenshot=False))
        self.info_set('识别文字块数', len(texts))
        # 原生 info_set 会写入日志，正文只交给预览窗口。
        og.my_app.ready.emit(view.copy() if self.config['同时预览截图'] else None,
                             '\n'.join(texts) or '未识别到文字')
        self.log_info(f'OCR 完成，共 {len(texts)} 个文字块')