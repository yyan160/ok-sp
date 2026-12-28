"""非 1920×1080 客户区的模板缩放补偿。

游戏在其他分辨率下并非按比例整体缩放界面：3840×2160 缩回 1920×1080 后，各控件与模板
相差约 ±1–3%，方向不一（实测「开始制作」在 0.98 倍模板处 0.920、原尺寸 0.886；
「咖啡工坊」标题在 1.01 倍处 0.947、原尺寸 0.866）。错误模板缩放后最高约 0.69，
与 0.92 门槛差距不变。

install() 让 OK 的 FeatureSet 在帧来自其他尺寸时，取原尺寸及附近比例中最高分的一组结果，
再并入其他比例在别处的命中：位置重叠的算同一个，不同位置的都保留，调用方才能据此拒绝多个目标。
1920×1080 客户区只比一次，行为不变。阈值、唯一性和搜索区域都沿用调用方的参数。
"""
import threading
from time import monotonic

TEMPLATE_SCALES = (.99, 1.01, .98, 1.02, .97, 1.03)
GOOD_ENOUGH = .97  # 原尺寸已达此分时不再补试
HOPELESS = .20      # 小图标原尺寸比门槛低这么多时不补试：补偿只多 0.03～0.09 分，补试却让每帧慢 7 倍
SMALL_ICON = 60     # 长边不超过此值的是小图标，1% 一档已不到一个像素；更大的模板要再细找比例
RECHECK = 1.        # 已知比例没匹配上时，最多每隔这么久再把各比例重找一遍
_cache = {}
_learned = {}       # (模板名, 模板尺寸, 灰度, 客户区) -> [已确认的比例, 上次全面查找的时间]
_lock = threading.Lock()
_installed = []


def scaled_template(template, s):
    import cv2
    key = (id(template), s)
    with _lock:
        hit = _cache.get(key)
        if hit is not None and hit[0] is template:
            return hit[1]
    size = (max(1, round(template.shape[1]*s)), max(1, round(template.shape[0]*s)))
    out = cv2.resize(template, size, interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
    with _lock:
        if len(_cache) > 4096:
            _cache.clear()
        _cache[key] = (template, out)
    return out


def active(mat):
    """帧为 1920×1080 且由其他尺寸客户区缩放而来时才补偿。"""
    from src.resolution import BASE, scaled_from_other_size
    return (getattr(mat, 'shape', None) is not None and tuple(mat.shape[1::-1]) == BASE
            and scaled_from_other_size())


def _overlap(a, b):
    """与 OK 的 filter_and_sort_matches 同一标准：两框相交即为同一处。"""
    return (a.x < b.x+b.width and b.x < a.x+a.width
            and a.y < b.y+b.height and b.y < a.y+a.height)


def install():
    """包装 OK 的 FeatureSet.find_one_feature；重复调用无副作用。"""
    import cv2
    from ok.feature.Box import Box
    from ok.feature.FeatureSet import FeatureSet
    if _installed:
        return
    original = FeatureSet.find_one_feature

    def find_one_feature(self, mat, category_name, *args, **kw):
        if args or kw.get('target_height') or kw.get('canny_lower') or not active(mat):
            return original(self, mat, category_name, *args, **kw)
        from src.resolution import source_size
        shape = kw['template'].shape[:2] if kw.get('template') is not None else None
        key = (category_name, shape, bool(kw.get('use_gray_scale')), source_size())
        known = _learned.get(key)
        plain = (kw.get('mask_function') is None and kw.get('box') is None and kw.get('x', -1) != -1
                 and getattr(self.feature_dict.get(category_name), 'mask', None) is None)
        if known is not None and plain:
            # 同一控件在同一分辨率下比例固定：先只按记住的比例比一次。
            if known[0] == 1.:
                results = original(self, mat, category_name, **kw)
            else:
                base = kw.get('template')
                base = self.feature_dict[category_name].mat if base is None else base
                results = original(self, mat, category_name, **dict(kw, template=scaled_template(base, known[0])))
                for b in results:
                    b.name = category_name
            if results:
                return with_others(self, mat, category_name, results, known[0], **kw)
            if known[0] != 1.:
                # 中央提示放大着出现，记住的可能是放大途中的比例；停稳后要按原尺寸也认得出，不能等到下次重找。
                results = original(self, mat, category_name, **kw)
                if results:
                    return with_others(self, mat, category_name, results, 1., **kw)
            if monotonic() - known[1] < RECHECK:
                return results
            known[1] = monotonic()
        found = [1.]
        results = search(self, mat, category_name, found, **kw)
        if len(results) == 1 and plain:
            _learned[key] = [found[0], monotonic()]
        return with_others(self, mat, category_name, results, found[0], **kw)

    def explicit_region(self, category_name, kw):
        """原调用按模板自身位置和容差搜索时，换成显式区域，并按最大比例放宽。"""
        if kw.get('template') is not None or kw.get('box') is not None or kw.get('x', -1) != -1:
            return kw
        feature = self.feature_dict[category_name]
        hv = kw.get('horizontal_variance') or self.default_horizontal_variance
        vv = kw.get('vertical_variance') or self.default_vertical_variance
        dx = round(self.width*hv + feature.width*.03) + 1
        dy = round(self.height*vv + feature.height*.03) + 1
        x0, y0 = max(0, feature.x-dx), max(0, feature.y-dy)
        x1 = min(self.width, feature.x+feature.width+dx)
        y1 = min(self.height, feature.y+feature.height+dy)
        return dict(kw, box=Box(x0, y0, x1-x0, y1-y0, name=category_name))

    def with_others(self, mat, category_name, results, used, **kw):
        """已有命中时，把其他比例在别处的命中也并进来。limit=1 的调用方只要最高分，不需要。"""
        limit = kw.get('limit', 0)
        feature = self.feature_dict.get(category_name)
        if (not results or limit == 1 or limit and len(results) >= limit
                or kw.get('mask_function') is not None or getattr(feature, 'mask', None) is not None):
            return results
        template = kw.get('template')
        if template is None:
            template = feature.mat
        kw = explicit_region(self, category_name, kw)
        th, tw = template.shape[:2]
        if kw.get('box') is not None:
            wide, high = kw['box'].width, kw['box'].height
        elif kw.get('x', -1) != -1:
            wide = (kw['width'] if kw.get('width', -1) != -1 else kw['to_x']-kw['x'])*mat.shape[1]
            high = (kw['height'] if kw.get('height', -1) != -1 else kw['to_y']-kw['y'])*mat.shape[0]
        else:
            high, wide = mat.shape[:2]
        small = min(TEMPLATE_SCALES)
        if wide + 2 < 2*int(tw*small) and high + 2 < 2*int(th*small):
            return results  # 区域放不下两个不重叠的目标
        wanted = kw.get('threshold') or self.default_threshold
        fine = max(th, tw) > SMALL_ICON and kw.get('match_method') in (None, cv2.TM_CCOEFF_NORMED)
        others = []

        def look(scale, threshold, **more):
            try:
                return original(self, mat, category_name, **dict(
                    kw, template=scaled_template(template, scale), threshold=threshold, limit=0, **more))
            except ValueError:
                return []

        for scale in (1., *TEMPLATE_SCALES):
            if scale == used:
                continue
            # 长条文字的比例差半档就掉分：差一点到门槛的位置，在它周围细找比例，仍按原门槛判断。
            for spot in look(scale, wanted-HOPELESS if fine else wanted):
                if any(_overlap(spot, b) for b in results):
                    continue
                if spot.confidence >= wanted:
                    others.append(spot)
                    continue
                pad = 4 + round(max(th, tw)*.01)
                area = Box(spot.x-pad, spot.y-pad, spot.width+2*pad, spot.height+2*pad, name=category_name)
                for step in (-.005, -.0025, .0025, .005):
                    others.extend(look(round(scale+step, 4), wanted, box=area))
        merged = list(results)
        for b in sorted(others, key=lambda b: -b.confidence):
            if not any(_overlap(b, kept) for kept in merged):
                b.name = category_name
                merged.append(b)
        return merged[:limit] if limit else merged

    def search(self, mat, category_name, found, **kw):
        results = original(self, mat, category_name, **kw)
        top = max((b.confidence for b in results), default=0)
        if top >= GOOD_ENOUGH:
            return results
        template = kw.get('template')
        if template is None:
            feature = self.feature_dict.get(category_name)
            if feature is None:
                return results
            template = feature.mat
            kw = explicit_region(self, category_name, kw)
        if kw.get('mask_function') is None and getattr(self.feature_dict.get(category_name), 'mask', None) is not None:
            return results  # 带掩码的模板不换图，避免掩码与模板尺寸不符
        wanted = kw.get('threshold') or self.default_threshold
        if max(template.shape[:2]) <= SMALL_ICON and not results and kw.get('match_method') in (None, cv2.TM_CCOEFF_NORMED) and wanted > HOPELESS + .1:
            probe = dict(kw, threshold=wanted-HOPELESS, limit=1)
            if not original(self, mat, category_name, **probe):
                return results
        if max(template.shape[:2]) > SMALL_ICON and kw.get('match_method') in (None, cv2.TM_CCOEFF_NORMED):
            # 长条文字差 0.3% 就错开一个像素：先粗后细找准比例，再按调用方原来的门槛匹配一次。
            def score(s):
                try:
                    hits = original(self, mat, category_name,
                                    **dict(kw, template=scaled_template(template, s), threshold=.01, limit=1))
                except ValueError:
                    return 0.
                return max((b.confidence for b in hits), default=0.)
            wanted = kw.get('threshold') or self.default_threshold
            tried = {1.: top or score(1.)}
            for step in (.01, .005, .0025):
                if step < .01 and max(tried.values()) < wanted - HOPELESS:
                    return results
                middle = max(tried, key=tried.get)
                near = TEMPLATE_SCALES if step == .01 else (middle-step, middle+step)
                for s in near:
                    s = round(s, 4)
                    if s not in tried:
                        tried[s] = score(s)
            exact = max(tried, key=tried.get)
            if tried[exact] <= top:
                return results
            alt = original(self, mat, category_name, **dict(kw, template=scaled_template(template, exact)))
            for b in alt:
                b.name = category_name
            if alt:
                found[0] = exact
            return alt or results
        for s in TEMPLATE_SCALES:
            try:
                alt = original(self, mat, category_name, **dict(kw, template=scaled_template(template, s)))
            except ValueError:
                continue
            best = max((b.confidence for b in alt), default=0)
            if best > top:
                for b in alt:
                    b.name = category_name
                results, top, found[0] = alt, best, s
        return results

    FeatureSet.find_one_feature = find_one_feature
    _installed.append(original)


def uninstall():
    """恢复 OK 原有的 find_one_feature（供测试隔离）。"""
    from ok.feature.FeatureSet import FeatureSet
    if _installed:
        FeatureSet.find_one_feature = _installed.pop()
        _learned.clear()
