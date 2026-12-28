"""咖啡订单辅助识别。复用 OK 已加载的模板和当前帧选项。"""
# Adapted from silverpalace-auto/coffee/coffee.py (cb9afc49), tile/scores/order.
# Copyright (c) 2026 Gloaming02 MIT — licenses/silverpalace-auto-MIT.txt
import cv2
import numpy as np

BEANS = ('fruit', 'wine', 'wood')
CUPS = ('small', 'medium', 'large')
BASE_ADDINS = ('milk', 'ice', 'water')
SYRUPS = ('vanilla', 'nut', 'sugar')
EXTRAS = (*BASE_ADDINS, *SYRUPS, 'cream')
NAMES = dict(zip(BEANS + CUPS + EXTRAS, ('果香型', '酒香型', '木香型', '小杯', '中杯', '大杯', '牛奶', '冰块', '热水',
                                         '香草糖浆', '榛果糖浆', '焦糖糖浆', '雪顶')))


def _bottle_color(image):
    """瓶身中段，避开瓶盖、标签与边缘。BGR 的相对色差减小整体亮度变化的影响。"""
    h, w = image.shape[:2]
    band = image[h//3:h*3//5, w//3:w*2//3, :3].astype(np.float32)
    b, g, r = band.transpose(2, 0, 1)
    mask = (r > 105) & (r - b > 55)
    if not mask.size or mask.mean() < .20:
        return None
    return float(np.median((g[mask] - b[mask]) / (r[mask] - b[mask])))


def recover_addin(frame, features, x):
    """复核一个未解释的非空格中的热水或糖浆。返回键名和诊断。? 表示已定位瓶子但口味不确定。"""
    if features is None:
        return None, '模板集不可用'
    scores, boxes, templates = {}, {}, {}
    for key in BEANS + CUPS + EXTRAS:
        name = 'sp_auto_coffee_' + key
        if not features.feature_exists(name):
            return None, '缺少订单模板'
        # 在当前格内取每种候选的最高分，不与邻格已识别的牛奶、杯型等比较。
        hits = features.find_feature(frame, name, x=(x-49)/1920, y=208/1080,
                                     to_x=(x+49)/1920, to_y=340/1080, threshold=.50, limit=1)
        scores[key] = 0.
        if hits:
            box = hits[0]
            if (not np.isfinite(box.confidence) or box.width <= 0 or box.height <= 0
                    or not (x-49 <= box.x and box.x+box.width <= x+49
                            and 208 <= box.y and box.y+box.height <= 340)):
                return None, '候选越界或无效'
            scores[key] = float(box.confidence)
            boxes[key] = box
            templates[key] = features.feature_dict[name].mat

    note = '香草/榛果/焦糖 ' + '/'.join(f'{scores[k]:.3f}' if k in boxes else '<0.50' for k in SYRUPS)
    best, second = sorted(scores, key=scores.get, reverse=True)[:2]
    if best not in boxes:
        return None, '和已知的图标都不像'
    if best not in SYRUPS:
        note = f'最像{NAMES[best]} {scores[best]:.3f}，其次{NAMES[second]} {scores[second]:.3f}'
    if best == 'water':
        # 无杯型时热水壶会移到第二格。只在同格明显领先，且壶盖与壶身均吻合时补认。
        if scores[best] < .85 or scores[best] - scores[second] < .12:
            return None, note + '，热水证据不足'
        box, ref = boxes[best], templates[best]
        patch = box.crop_frame(frame[:, :, :3])
        from src.template_scale import active
        if patch.shape != ref.shape and active(frame) and patch.size and patch.ndim == ref.ndim:
            # 其他分辨率下命中框来自缩放后的模板，按模板尺寸比对壶盖和壶身
            patch = cv2.resize(patch, ref.shape[1::-1], interpolation=cv2.INTER_AREA)
        if patch.shape != ref.shape or patch.shape[0] < 2:
            return None, note + '，热水模板尺寸不符'
        mid = patch.shape[0] // 2
        for part in (slice(None, mid), slice(mid, None)):
            score = cv2.matchTemplate(patch[part], ref[part], cv2.TM_CCOEFF_NORMED)[0, 0]
            if not np.isfinite(score) or score < .78:
                return None, note + '，水壶局部不一致'
        return 'water', note + '，单格确认'

    if best not in SYRUPS or scores[best] < .85:
        return None, note + '，相似度不够'
    if scores[best] >= .90 and scores[best] - scores[second] >= .05:
        return best, note + '，单格确认'

    # 只有两种暖色瓶同时命中同一位置才比较颜色。不能仅凭瓶形或颜色猜另一种配料。
    if ({best, second} != {'nut', 'sugar'} or scores[second] < .80
            or scores[second] - max(v for k, v in scores.items() if k not in ('nut', 'sugar')) < .03):
        return None, note + '，候选不明确'
    a, b = boxes[best], boxes[second]
    if abs(a.x-b.x) > 4 or abs(a.y-b.y) > 4:
        return None, note + '，瓶身位置冲突'
    patch = a.crop_frame(frame)
    color = _bottle_color(patch)
    refs = {k: _bottle_color(templates[k]) for k in ('nut', 'sugar')}
    if color is None or None in refs.values():
        return '?', note + '，瓶身颜色不足'
    delta = {k: abs(color-ref) for k, ref in refs.items()}
    first, other = sorted(delta, key=delta.get)
    if delta[first] > .14 or delta[other] - delta[first] < .15:
        return '?', note + '，瓶身颜色不明确'
    return first, note + '，瓶身颜色确认'
