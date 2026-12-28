"""主菜单首页的固定标志和左侧小格。坐标按 1920×1080 计算。"""

TODO_LOCKED = '「待办事项」未解锁，请先推进主线'
# 左侧两排各三格，只允许点文字所在的区域。
TODO_AREAS = ((501, 445, 619, 515), (627, 445, 706, 515), (737, 445, 816, 515),
              (517, 565, 596, 635), (627, 565, 706, 635), (737, 565, 816, 635))


def first_page_mark(hit):
    # 邮件和齿轮在第二页也可能看得到，改用首页的侦探行令或城中大事。
    return hit('pass_entry', 1395, 392, 1535, 516, .85) or hit('events_entry', 375, 445, 520, 512, .85)


def todo_point(hit, scales=(1.,)):
    # 2560×1440 下这四个字缩放回来大 3%，原大只有 .845。门槛不变，由调用方决定要不要多比一档。
    for scale in scales:
        point = hit('roam_entry', 501, 445, 835, 635, .85, **({} if scale == 1. else {'scale': scale}))
        if point and any(x <= point[0] < r and y <= point[1] < b for x, y, r, b in TODO_AREAS):
            return point


def bag_moved(hit):
    # 入口漏认或被挡住时不能直接报未解锁。还要看到背包从第二排移到第一排末尾。
    return (not hit('menu_label', 490, 568, 632, 644, .82)
            and hit('menu_label', 720, 445, 835, 515, .82))
