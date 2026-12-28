"""可独立调用的 OK FeatureSet 单目标匹配。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Feature:
    name: str
    region: tuple[float, float, float, float]  # x0,y0,x1,y1

def valid_point(point):
    return (isinstance(point, tuple) and len(point) == 2
            and all(type(v) is int for v in point)
            and 0 <= point[0] < 1920 and 0 <= point[1] < 1080)


def unique_hit(frame, features, spec, threshold=.92, *, gray=False, scale=1.0, below=0):
    """Only existing OK FeatureSet; no OCR, image saves, or diagnostic output.

    below：上面这么多行被角标盖住时，只比模板余下的部分，返回的仍是整个图标的中心。"""
    if not features or not features.check_size(frame) or not features.feature_exists(spec.name):
        return None
    x, y, r, b = spec.region
    h, w = frame.shape[:2]
    import cv2
    template = features.feature_dict[spec.name].mat
    options = {'use_gray_scale': True} if gray else {}
    if scale != 1.0:
        template = cv2.resize(template, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        options['template'] = template
    if below:
        below = round(below*scale)
        options['template'] = template = template[below:]
    if (template.shape[0] > (b-y)*h or template.shape[1] > (r-x)*w
            or max(v[0] for v in cv2.meanStdDev(template)[1]) < 5):
        raise RuntimeError('无效视觉模板')
    # Existing matcher receives normalized region; reject clipped/ambiguous results.
    hits = features.find_feature(frame, spec.name, threshold=threshold,
                                 x=x, y=y, to_x=r, to_y=b, limit=2, **options) or ()
    if len(hits) > 1:
        raise RuntimeError('视觉目标存在多个匹配')
    if not hits:
        return None
    hit = hits[0]
    if (hit.width <= 0 or hit.height <= 0 or
            not (x*w <= hit.x and hit.x+hit.width <= r*w and
                 y*h <= hit.y and hit.y+hit.height <= b*h)):
        return None
    cx, cy = hit.center()
    cy -= below/2
    p = round(cx*1920/w), round(cy*1080/h)
    return p if valid_point(p) else None
