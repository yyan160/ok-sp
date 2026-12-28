"""在人物前方找同一图标的不同大小。玩法给出图标、搜索范围和下方的名字。"""


def signs(frame, task, icon, area, threshold):
    """每个大小只取最高分及其附近以外的另一处，供调用方排除多个目标。"""
    import cv2

    features = getattr(getattr(task, 'executor', None), 'feature_set', None)
    key = 'sp_auto_'+icon
    # OK 按需加载模板。离线读图时也可以直接使用已载入的模板。
    if callable(getattr(features, 'feature_exists', None)):
        features.feature_exists(key)
    feature = getattr(features, 'feature_dict', {}).get(key)
    if feature is None:
        return []
    x, y, r, b = area
    view = cv2.cvtColor(frame[y:b, x:r, :3], cv2.COLOR_BGR2GRAY)
    image = cv2.cvtColor(feature.mat, cv2.COLOR_BGR2GRAY)
    found = []
    for scale in (.83, .88, .93, .98, 1.03, 1.08, 1.13):
        sample = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        h, w = sample.shape[:2]
        scores = cv2.matchTemplate(view, sample, cv2.TM_CCOEFF_NORMED)
        for _ in range(2):
            _, score, _, (i, j) = cv2.minMaxLoc(scores)
            if score < threshold:
                break
            found.append((score, x+i+w//2, y+j+h//2, scale))
            scores[max(0, j-8):j+9, max(0, i-8):i+9] = 0
    return found


def named_icon(frame, task, found, distance, name):
    from src.daily_flow.ocr import region_is
    _, x, y, scale = max(found)
    if any(abs(cx-x) > 8 or abs(cy-y) > 8 for _, cx, cy, _ in found):
        return None
    # 图标到字的距离和字宽随招牌一起缩放，和镜头高度无关。
    cy = y+round(distance*scale)
    width = round(72*scale)
    if region_is(frame, task, (x-width, cy-22, x+width, cy+22), name):
        return x, y
    return None


def prompt_words(frame, task, key, minimum):
    """只读 F 右侧同一行。暗场返回 None，文字未读到返回空元组。"""
    from src.daily_flow.ocr import read_region_words
    x, y = key
    # 淡入时整块提示已有足够多的浅色点，但名字的白色笔画还没亮起来。
    if ((frame[544:587, 1012:1147, :3].min(axis=2) > 175).sum() < minimum
            or (frame[y-14:y+14, x+109:x+205, :3].min(axis=2) >= 220).sum() < 30):
        return None
    if not callable(getattr(task, 'ocr', None)):
        return ()
    return read_region_words(frame, task, x+106, y-18, x+215, y+18)
