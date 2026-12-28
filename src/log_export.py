"""只在导出日志时缩小截图，保留框架的筛选、排序和大小限制。"""
import os
from inspect import signature
from pathlib import Path
from tempfile import TemporaryDirectory


def _jpeg(path):
    import cv2
    import numpy as np

    source = path.read_bytes()
    image = cv2.imdecode(np.frombuffer(source, np.uint8), cv2.IMREAD_UNCHANGED)
    if image is None:
        return
    height, width = image.shape[:2]
    if image.ndim == 3 and image.shape[2] == 4 and image[:, :, 3].min() != 255:
        return  # 不把透明区域里藏着的内容写进 JPEG
    if width > 1920:
        image = cv2.resize(image, (1920, max(1, round(height * 1920 / width))), interpolation=cv2.INTER_AREA)
    ok, data = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 85, cv2.IMWRITE_JPEG_OPTIMIZE, 1])
    if ok and data.nbytes < len(source):
        return data


def _pictures(files):
    # 框架逐个取文件，先看大小再写入压缩包。临时图只需留到它取下一张。
    names = {name.casefold() for _, _, name in files}
    for entry in files:
        mtime, path, name = entry
        suffix = path.suffix.lower()
        if name.startswith('logs/') or suffix not in ('.png', '.jpg', '.jpeg'):
            yield entry
            continue
        target = name
        if suffix == '.png':
            target = name[:-4] + '.jpg'
            if target.casefold() in names:
                target = name[:-4] + '.jpeg'
            if target.casefold() in names:
                yield entry
                continue
        try:
            data = _jpeg(path)
            if data is not None:
                with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
                    copy = Path(folder, 'image.jpg')
                    copy.write_bytes(data)
                    os.utime(copy, (mtime, mtime))
                    yield mtime, copy, target
                continue
        except Exception:
            pass  # 坏图、编码失败或临时目录不可写时，仍让框架按原文件打包
        yield entry


def install():
    """两个界面的日志页都在后台调用同一个打包函数。接口变了就保留原样。"""
    try:
        from ok.util import log_export
        original = log_export._recent_files
        if (original.__module__ != log_export.__name__ or original.__name__ != '_recent_files'
                or tuple(signature(original).parameters) != ('folders', 'cutoff', 'result')
                or tuple(signature(log_export.build_log_archive).parameters) != (
                    'zip_path', 'log_folders', 'image_folders', 'max_bytes', 'max_age_seconds', 'now', 'info_lines')):
            return

        def recent(folders, cutoff, result):
            return _pictures(original(folders, cutoff, result))

        log_export._recent_files = recent
    except Exception:
        return
