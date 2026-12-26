"""连接状态里的「OCR」按钮：先遮住左下 UID 再认字。

框架自带的写法直接认整张画面，UID 会跟着写进日志和截图目录的 ocr_result.txt，导出日志时一起打包。
"""
import os


def install():
    from ok.ui.qt.shell import diagnostics
    diagnostics._ocr_log = read_screen  # 框架按下按钮后在线程里调用它


def read_screen():
    """除了先遮住 UID，其余和框架原来一样：认字、记日志、写 ocr_result.txt、打开截图目录。

    没遮成就不认字：宁可这次没有结果，也不把 UID 写进日志。
    """
    from ok import og
    from ok.ui.qt.shell import diagnostics
    from ok.ui.qt.util.Alert import alert_error, alert_info
    from ok.util.blur import apply_blur_areas, get_blur_algorithm
    try:
        if og.executor.paused:
            return alert_error(diagnostics._tr('Please Start First'))
        frame = og.executor.frame
        if frame is None:  # 不能把空画面交给 ocr，它会自己去取没遮过的
            return alert_error('没有收到画面，请检查绑定、窗口状态和截图方式。')
        view = apply_blur_areas(frame, og.config.get('blur_area'), get_blur_algorithm(getattr(og, 'global_config', None)))
        if view is frame:  # 遮挡设置缺失、出错或区域无效时，框架原样交回同一张画面
            return alert_error('没能遮住左下角的 UID，这次没有认字。')
        result = og.executor.get_all_tasks()[0].ocr(frame=view, log=True, screenshot=True)
        alert_info(diagnostics._tr(f'OCR success (Logged): {result}'))
        folder = og.ok.screenshot.screenshot_folder
        if folder:
            if result:
                with open(os.path.join(folder, 'ocr_result.txt'), 'w', encoding='utf-8') as file:
                    file.writelines(f'{box.name}, {box}, {box.confidence}\n' for box in result)
            diagnostics.open_explorer_folder(os.path.abspath(folder))
    except Exception as error:
        diagnostics.logger.error('debug ocr_log exception', error)
