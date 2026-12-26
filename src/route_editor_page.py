"""大世界自定义路线离线编辑器界面组件（#388）。

可独立实例化的可测试 Qt 组件，通过依赖注入接收编辑会话（RouteEditorSession），
不修改任务注册与主窗口配置（避让 #386），不直接引用游戏输入驱动或定位内部实现。
所有 Qt 与框架控件均在 build_page 内按需导入，保持模块顶层可在无 Qt/OK 环境下离线导入。
首版仅使用合成定位序列进行离线录制、预览、单段重录、停靠点编辑、保存与重新打开，不发送任何游戏输入。
"""
from dataclasses import replace

TITLE = '路线编辑'
OFFLINE_NOTICE = (
    '离线编辑模式：无需地图定位资源即可新建、编辑、预览与保存（仅使用合成定位序列，不启动游戏、不连接设备、不发送游戏输入）；'
    '实时录制需 #188 定位校准、单段试走需 #190 跟线，当前保持禁用。'
)

SUPPORTED_STOP_ACTIONS = ('waypoint', 'chest_interact', 'pause', 'observe')
STOP_ACTION_LABELS = {
    'waypoint': '途径点',
    'chest_interact': '开箱交互点',
    'pause': '驻停确认',
    'observe': '观察核对',
}
PAUSE_REASON_TEXT = {
    'loading': '画面加载中，暂停采样',
    'floor': '楼层不明或非地面层，暂停采样',
    'frozen': '定位画面冻结或时间戳停滞，暂停采样',
    'stale': '重复或过期画面，跳过采样',
    'invalid': '定位数据无效，暂停采样',
    'gap': '定位间隔过长，暂停采样',
    'confirming': '等待连续新帧核实，暂不采样',
    'flat': '黑屏或无纹理画面，暂停采样',
    'no_match': '与地图对不上（菜单、遮挡或界外），暂停采样',
    'covered': '小地图局部被遮挡，暂停采样',
    'ambiguous': '相似街区无法区分，暂停采样',
    'edge': '贴近地图边缘无法核对，暂停采样',
    'jump': '位置突变，禁止直接连线',
    'external': '定位已重置，等待重新确认',
    'localization_gap': '定位失效期间存在位移缺口，不可直接连成可走路线',
    'epoch_changed': '重定位轮次切换且偏离原位置，不可直接连线',
}


def _load_kit():
    """优先复用 ok-sp 现有 ok.ui.qt.kit 控件；无 ok 运行库时回退到标准 PySide6 控件。"""
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QComboBox, QFrame, QLabel, QPushButton

    palette = {
        'text': '#1d2230',
        'text_secondary': '#556070',
        'surface': '#f5f7fb',
        'border': '#ccd4e0',
        'success': '#1e824c',
        'warning': '#b96d00',
        'danger': '#c0392b',
        'link': '#2b5cc4',
    }

    try:
        from ok.ui.qt.kit import Button, Card, ComboBox, Label, theme

        def _kit_color(name):
            try:
                return theme.color(name)
            except KeyError:
                return QColor(palette.get(name, '#1d2230'))

        return Button, Card, ComboBox, Label, _kit_color
    except Exception:
        pass

    class _Button(QPushButton):
        def __init__(self, text='', icon=None, variant='secondary', size='normal', hint=None, parent=None):
            super().__init__(text, parent)
            if hint:
                self.setToolTip(hint)

    class _Card(QFrame):
        def __init__(self, parent=None, look='default'):
            super().__init__(parent)
            self.setFrameShape(QFrame.Shape.StyledPanel)

    class _ComboBox(QComboBox):
        def __init__(self, items=None, parent=None):
            super().__init__(parent)
            if items:
                self.addItems(list(items))

    class _Label(QLabel):
        def __init__(self, text='', role='body', parent=None, word_wrap=False):
            super().__init__(text, parent)
            self.setWordWrap(word_wrap)

    def _color(name):
        return QColor(palette.get(name, '#1d2230'))

    return _Button, _Card, _ComboBox, _Label, _color


def build_page(
    session,
    *,
    scenario=None,
    synth_provider=None,
    parent=None,
):
    """构建离线可测试的路线编辑器组件（QWidget）。

    参数：
    - session: 由调用方传入的 RouteEditorSession 实例（保持页面与流程/定位包边界解耦）。
    - scenario: 可选的合成场景对象（提供 resource、start、segment_sequences、rerecord_mid_connected）。
    - synth_provider: 可选回调函数 (mode, index, route) -> (label, fixes)。
    """
    if session is None:
        raise ValueError('build_page 需要传入路线编辑会话 session')

    from math import atan2, cos, sin
    from PySide6.QtCore import QPointF, QRectF, Qt, Signal
    from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPainterPath, QPen
    from PySide6.QtWidgets import (
        QBoxLayout,
        QFrame,
        QHBoxLayout,
        QLineEdit,
        QListWidget,
        QListWidgetItem,
        QScrollArea,
        QSizePolicy,
        QVBoxLayout,
        QWidget,
    )

    Button, Card, ComboBox, Label, color_of = _load_kit()

    class RouteCanvas(QWidget):
        """路线轨迹画布：区分起点、终点、可走路段、停靠点、中断段、断开缺口与预览光标。"""

        def __init__(self, parent=None):
            super().__init__(parent)
            self.route = None
            self.links = ()
            self.selected_segment = -1
            self.recording_points = ()
            self.recording_paused_reason = ''
            self.preview_frame = None
            self.last_paint_summary = {}
            self.setMinimumSize(260, 240)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        def sync(self, route, links=(), selected_segment=-1, recording_points=(), paused_reason='', preview_frame=None):
            self.route = route
            self.links = tuple(links)
            self.selected_segment = selected_segment
            self.recording_points = tuple(recording_points)
            self.recording_paused_reason = paused_reason
            self.preview_frame = preview_frame
            self.update()

        def _bounds(self):
            xs, ys = [], []
            if self.route is not None:
                xs.append(self.route.start.u)
                ys.append(self.route.start.v)
                for seg in self.route.segments:
                    for pt in seg.points:
                        xs.append(pt.u)
                        ys.append(pt.v)
                for st in self.route.stops:
                    xs.append(st.u)
                    ys.append(st.v)
            for pt in self.recording_points:
                xs.append(pt.u)
                ys.append(pt.v)
            if not xs:
                return 0.0, 0.0, 400.0, 300.0
            min_x, max_x = min(xs), max(xs)
            min_y, max_y = min(ys), max(ys)
            pad_x = max(25.0, (max_x - min_x) * 0.16)
            pad_y = max(25.0, (max_y - min_y) * 0.16)
            return min_x - pad_x, min_y - pad_y, max_x + pad_x, max_y + pad_y

        def _project(self, u, v, bounds, rect):
            x0, y0, x1, y1 = bounds
            span_x = max(1.0, x1 - x0)
            span_y = max(1.0, y1 - y0)
            scale = min(rect.width() / span_x, rect.height() / span_y)
            ox = rect.left() + (rect.width() - span_x * scale) / 2.0
            oy = rect.top() + (rect.height() - span_y * scale) / 2.0
            return QPointF(ox + (u - x0) * scale, oy + (v - y0) * scale)

        @staticmethod
        def _draw_arrow(painter, p1, p2, color):
            dx, dy = p2.x() - p1.x(), p2.y() - p1.y()
            if dx * dx + dy * dy < 144.0:
                return
            mid = QPointF((p1.x() + p2.x()) / 2.0, (p1.y() + p2.y()) / 2.0)
            ang = atan2(dy, dx)
            size = 7.0
            left = QPointF(mid.x() - size * cos(ang - 0.5), mid.y() - size * sin(ang - 0.5))
            right = QPointF(mid.x() - size * cos(ang + 0.5), mid.y() - size * sin(ang + 0.5))
            painter.setPen(QPen(color, 1.8))
            painter.drawLine(mid, left)
            painter.drawLine(mid, right)

        def paintEvent(self, _event):
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            area = QRectF(self.rect()).adjusted(8, 8, -8, -8)

            bg = QColor(color_of('surface'))
            border = QColor(color_of('border'))
            text_col = QColor(color_of('text'))
            muted = QColor(color_of('text_secondary'))
            ok_col = QColor(color_of('success'))
            warn_col = QColor(color_of('warning'))
            bad_col = QColor(color_of('danger'))
            link_col = QColor(color_of('link'))

            painter.setPen(QPen(border, 1.0))
            painter.setBrush(QBrush(bg))
            painter.drawRoundedRect(area, 12, 12)

            summary = {
                'walkable_segments': 0,
                'interrupted_segments': 0,
                'broken_links': 0,
                'stops': 0,
                'has_start': False,
                'has_end': False,
                'has_preview': False,
                'recording_points': len(self.recording_points),
            }

            if self.route is None:
                painter.setPen(muted)
                painter.drawText(area, Qt.AlignmentFlag.AlignCenter, '请新建或打开路线')
                painter.end()
                self.last_paint_summary = summary
                return

            inner = area.adjusted(18, 22, -18, -22)
            bounds = self._bounds()

            grid_pen = QPen(border, 0.7, Qt.PenStyle.DotLine)
            painter.setPen(grid_pen)
            for i in range(1, 5):
                gx = inner.left() + inner.width() * i / 5.0
                gy = inner.top() + inner.height() * i / 5.0
                painter.drawLine(QPointF(gx, inner.top()), QPointF(gx, inner.bottom()))
                painter.drawLine(QPointF(inner.left(), gy), QPointF(inner.right(), gy))

            seg_colors = [link_col, QColor('#0e8a8a'), QColor('#6d4cc4'), QColor('#2d7d46')]
            broken_internal = {
                (lk.from_segment_id, lk.point_index)
                for lk in self.links
                if lk.kind == 'internal_gap' and not lk.connected
            }

            for s_idx, seg in enumerate(self.route.segments):
                if seg.interrupted:
                    summary['interrupted_segments'] += 1
                else:
                    summary['walkable_segments'] += 1
                base = warn_col if seg.interrupted else seg_colors[s_idx % len(seg_colors)]
                width = 3.6 if s_idx == self.selected_segment else 2.4
                style = Qt.PenStyle.DashLine if seg.interrupted else Qt.PenStyle.SolidLine
                pen = QPen(base, width, style, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                pts = [self._project(p.u, p.v, bounds, inner) for p in seg.points]
                for i in range(len(pts) - 1):
                    if (seg.segment_id, i) in broken_internal:
                        continue
                    painter.drawLine(pts[i], pts[i + 1])
                    if i % 3 == 0 or i == len(pts) - 2:
                        self._draw_arrow(painter, pts[i], pts[i + 1], base)
                        painter.setPen(pen)
                if pts:
                    label_pt = pts[len(pts) // 2]
                    painter.setPen(base)
                    tag = f'S{s_idx + 1}' + ('(中断)' if seg.interrupted else '')
                    painter.drawText(QPointF(label_pt.x() + 5, label_pt.y() - 5), tag)

            for lk in self.links:
                if lk.connected:
                    continue
                summary['broken_links'] += 1
                p1 = self._project(lk.from_point[0], lk.from_point[1], bounds, inner)
                p2 = self._project(lk.to_point[0], lk.to_point[1], bounds, inner)
                painter.setPen(QPen(bad_col, 2.6, Qt.PenStyle.DashDotLine))
                painter.drawLine(p1, p2)
                mid = QPointF((p1.x() + p2.x()) / 2.0, (p1.y() + p2.y()) / 2.0)
                painter.drawText(QPointF(mid.x() + 4, mid.y() - 4), f'断开 {lk.gap_px:.0f}px')

            if self.recording_points:
                rec_pts = [self._project(p.u, p.v, bounds, inner) for p in self.recording_points]
                rec_pen = QPen(link_col, 2.5, Qt.PenStyle.DashLine)
                painter.setPen(rec_pen)
                path = QPainterPath(rec_pts[0])
                for pt in rec_pts[1:]:
                    path.lineTo(pt)
                painter.drawPath(path)

            for st in self.route.stops:
                summary['stops'] += 1
                pt = self._project(st.u, st.v, bounds, inner)
                painter.setPen(QPen(text_col, 1.5))
                painter.setBrush(QBrush(warn_col if st.action == 'chest_interact' else link_col))
                painter.drawRect(QRectF(pt.x() - 4.5, pt.y() - 4.5, 9.0, 9.0))
                painter.drawText(QPointF(pt.x() + 7, pt.y() + 4), st.name)

            start_pt = self._project(self.route.start.u, self.route.start.v, bounds, inner)
            painter.setPen(QPen(Qt.GlobalColor.white, 1.6))
            painter.setBrush(QBrush(ok_col))
            painter.drawEllipse(start_pt, 7.0, 7.0)
            painter.setPen(ok_col)
            painter.drawText(QPointF(start_pt.x() + 9, start_pt.y() - 4), '起')
            summary['has_start'] = True

            end_model = self.route.end_point
            end_pt = self._project(end_model.u, end_model.v, bounds, inner)
            painter.setPen(QPen(Qt.GlobalColor.white, 1.6))
            painter.setBrush(QBrush(bad_col))
            painter.drawEllipse(end_pt, 6.5, 6.5)
            painter.setPen(bad_col)
            painter.drawText(QPointF(end_pt.x() + 9, end_pt.y() + 12), '终')
            summary['has_end'] = True

            if self.preview_frame is not None:
                summary['has_preview'] = True
                cur = self._project(self.preview_frame.u, self.preview_frame.v, bounds, inner)
                ring_col = bad_col if self.preview_frame.broken else link_col
                painter.setPen(QPen(ring_col, 2.8))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(cur, 10.5, 10.5)

            font = QFont(painter.font())
            font.setPointSize(9)
            painter.setFont(font)
            painter.setPen(muted)
            legend = f'起点(绿) · 终点(红) · 可走段(实线) · 断开(红虚线) · 停靠点(方块) | 坐标:{self.route.resource.coord_version}'
            painter.drawText(QPointF(area.left() + 12, area.top() + 16), legend)
            if self.recording_paused_reason:
                painter.setPen(bad_col)
                msg = PAUSE_REASON_TEXT.get(self.recording_paused_reason, self.recording_paused_reason)
                painter.drawText(QPointF(area.left() + 12, area.bottom() - 8), f'采样提示：{msg}')

            painter.end()
            self.last_paint_summary = summary

    class RouteEditorPage(QWidget):
        """离线自定义路线编辑器页面组件。"""
        route_changed = Signal()

        def __init__(self, parent=None):
            super().__init__(parent)
            self.session = session
            self.scenario = scenario
            self._synth_provider = synth_provider
            self._next_synth_idx = 0
            self._selected_segment = -1

            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.setSpacing(0)

            self.scroll_area = QScrollArea(self)
            self.scroll_area.setWidgetResizable(True)
            self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
            self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            outer.addWidget(self.scroll_area)

            content = QWidget()
            content.setObjectName('scrollContents')
            self.scroll_area.setWidget(content)

            root = QVBoxLayout(content)
            root.setContentsMargins(16, 12, 16, 14)
            root.setSpacing(8)

            def _wrapped(text, role):
                lbl = Label(text, role, word_wrap=True)
                lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                return lbl

            self.title_label = Label(TITLE, 'title')
            self.capability_label = _wrapped(OFFLINE_NOTICE, 'caption')
            root.addWidget(self.title_label)
            root.addWidget(self.capability_label)

            file_row_1 = QHBoxLayout()
            file_row_1.setSpacing(6)
            self.route_selector = ComboBox()
            self.route_selector.setMinimumWidth(140)
            self.open_button = Button('打开', variant='secondary', size='small')
            self.reopen_button = Button('重新打开', variant='secondary', size='small')
            self.new_button = Button('新建', variant='primary', size='small')
            self.name_input = QLineEdit()
            self.name_input.setPlaceholderText('路线名称')
            self.name_input.setText('临河区三段折返样例')
            self.name_input.setMinimumWidth(100)
            file_row_1.addWidget(self.route_selector)
            file_row_1.addWidget(self.open_button)
            file_row_1.addWidget(self.reopen_button)
            file_row_1.addWidget(self.new_button)
            file_row_1.addWidget(self.name_input, 1)
            root.addLayout(file_row_1)

            file_row_2 = QHBoxLayout()
            file_row_2.setSpacing(6)
            self.save_button = Button('保存', variant='primary', size='small')
            self.save_as_input = QLineEdit()
            self.save_as_input.setPlaceholderText('另存文件名（不含路径）')
            self.save_as_input.setMinimumWidth(100)
            self.save_as_button = Button('另存', variant='secondary', size='small')
            file_row_2.addWidget(self.save_button)
            file_row_2.addWidget(self.save_as_input, 1)
            file_row_2.addWidget(self.save_as_button)
            root.addLayout(file_row_2)

            action_bar = QHBoxLayout()
            action_bar.setSpacing(6)
            self.record_next_button = Button('录制下一段', variant='primary', size='small')
            self.finish_record_button = Button('结束录制', variant='secondary', size='small')
            self.rerecord_button = Button('单段重录', variant='secondary', size='small')
            self.cancel_button = Button('取消', variant='secondary', size='small')
            self.preview_button = Button('预览', variant='secondary', size='small')
            self.preview_prev_button = Button('上一步', variant='secondary', size='small')
            self.preview_next_button = Button('下一步', variant='secondary', size='small')
            for widget in (self.record_next_button, self.finish_record_button, self.rerecord_button,
                           self.cancel_button, self.preview_button, self.preview_prev_button,
                           self.preview_next_button):
                action_bar.addWidget(widget)
            action_bar.addStretch(1)
            root.addLayout(action_bar)

            locked_bar = QHBoxLayout()
            locked_bar.setSpacing(6)
            self.live_record_button = Button('实时录制（缺 #188 校准）', variant='secondary', size='small')
            self.live_record_button.setToolTip('缺少 #188 实机小地图定位校准，当前仅支持离线合成录制，不连接游戏。')
            self.live_record_button.setEnabled(False)
            self.trial_walk_button = Button('单段试走（缺 #190 跟线）', variant='secondary', size='small')
            self.trial_walk_button.setToolTip('缺少 #190 单区跟线与实机授权，当前禁止发送任何游戏输入。')
            self.trial_walk_button.setEnabled(False)
            locked_bar.addWidget(self.live_record_button)
            locked_bar.addWidget(self.trial_walk_button)
            locked_bar.addStretch(1)
            root.addLayout(locked_bar)

            self._body_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight)
            self._body_layout.setSpacing(10)
            self.canvas = RouteCanvas(self)
            self._body_layout.addWidget(self.canvas, 3)

            self.side_card = Card(self)
            self.side_card.setMinimumWidth(240)
            side = QVBoxLayout(self.side_card)
            side.setContentsMargins(12, 10, 12, 10)
            side.setSpacing(6)

            self.meta_label = _wrapped('未加载路线', 'secondary')
            side.addWidget(self.meta_label)

            side.addWidget(Label('轨迹段与连接状态', 'strong'))
            self.segment_list = QListWidget()
            self.segment_list.setMinimumHeight(82)
            self.segment_list.setMaximumHeight(120)
            side.addWidget(self.segment_list)

            side.addWidget(Label('停靠点编辑（仅受支持动作）', 'strong'))
            self.stop_list = QListWidget()
            self.stop_list.setMinimumHeight(68)
            self.stop_list.setMaximumHeight(96)
            side.addWidget(self.stop_list)

            stop_form = QHBoxLayout()
            stop_form.setSpacing(6)
            self.stop_name_input = QLineEdit()
            self.stop_name_input.setPlaceholderText('停靠点名称')
            self.stop_action_combo = ComboBox([STOP_ACTION_LABELS[a] for a in SUPPORTED_STOP_ACTIONS])
            stop_form.addWidget(self.stop_name_input, 1)
            stop_form.addWidget(self.stop_action_combo)
            side.addLayout(stop_form)

            self.stop_note_input = QLineEdit()
            self.stop_note_input.setPlaceholderText('停靠点备注（可选，不存键鼠脚本）')
            side.addWidget(self.stop_note_input)

            stop_btns = QHBoxLayout()
            stop_btns.setSpacing(6)
            self.add_stop_button = Button('添加停靠点', variant='secondary', size='small')
            self.update_stop_button = Button('更新停靠点', variant='secondary', size='small')
            self.delete_stop_button = Button('删除停靠点', variant='secondary', size='small')
            for btn in (self.add_stop_button, self.update_stop_button, self.delete_stop_button):
                stop_btns.addWidget(btn)
            side.addLayout(stop_btns)

            side.addWidget(Label('校验与兼容性诊断', 'strong'))
            self.diagnostic_label = _wrapped('暂无诊断', 'caption')
            side.addWidget(self.diagnostic_label)

            self._body_layout.addWidget(self.side_card, 2)
            root.addLayout(self._body_layout, 1)

            self.status_label = _wrapped(self.session.last_status, 'secondary')
            root.addWidget(self.status_label)

            self.new_button.clicked.connect(self.create_new_route)
            self.open_button.clicked.connect(self.open_selected_route)
            self.reopen_button.clicked.connect(self.reopen_current_route)
            self.save_button.clicked.connect(self.save_current_route)
            self.save_as_button.clicked.connect(self.save_as_route)
            self.record_next_button.clicked.connect(self.record_next_segment)
            self.finish_record_button.clicked.connect(self.finish_recording)
            self.rerecord_button.clicked.connect(self.rerecord_selected_segment)
            self.cancel_button.clicked.connect(self.cancel_action)
            self.preview_button.clicked.connect(self.toggle_preview)
            self.preview_prev_button.clicked.connect(lambda: self.step_preview(-1))
            self.preview_next_button.clicked.connect(lambda: self.step_preview(1))
            self.segment_list.currentRowChanged.connect(self._on_segment_selected)
            self.stop_list.currentRowChanged.connect(self._on_stop_selected)
            self.add_stop_button.clicked.connect(self.add_stop_from_form)
            self.update_stop_button.clicked.connect(self.update_selected_stop)
            self.delete_stop_button.clicked.connect(self.delete_selected_stop)

            self.refresh_file_list()
            self.refresh()
            self._update_responsive_layout()

        def _update_responsive_layout(self):
            narrow = self.width() > 0 and self.width() < 840
            direction = QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight
            if self._body_layout.direction() != direction:
                self._body_layout.setDirection(direction)
            self.canvas.setMinimumHeight(230 if narrow else 260)

        def resizeEvent(self, event):
            super().resizeEvent(event)
            self._update_responsive_layout()

        def _report_error(self, error: Exception):
            self.status_label.setText(f'操作未完成：{error}')

        def refresh_file_list(self):
            current = self.route_selector.currentText()
            files = self.session.store.list_files()
            self.route_selector.clear()
            if files:
                self.route_selector.addItems(list(files))
                if self.session.current_file in files:
                    self.route_selector.setCurrentText(self.session.current_file)
                elif current in files:
                    self.route_selector.setCurrentText(current)

        def create_new_route(self):
            try:
                if self.scenario is None:
                    raise ValueError('未配置合成起点场景，无法新建离线草稿')
                name = self.name_input.text().strip() or '新建离线探索路线'
                slug = f'route_{len(self.session.store.list_files()) + 1}'
                resource = self.scenario.resource
                if self.session.expected_resource_id:
                    resource = replace(resource, resource_id=self.session.expected_resource_id)
                if self.session.expected_coord_version:
                    resource = replace(resource, coord_version=self.session.expected_coord_version)
                self.session.new_route(name, resource, self.scenario.start, route_id=slug)
                self._next_synth_idx = 0
                self._selected_segment = -1
                self.refresh()
                self.route_changed.emit()
            except ValueError as error:
                self._report_error(error)

        def _next_synthetic_batch(self, mode: str, index: int | None = None):
            if self._synth_provider is not None:
                return self._synth_provider(mode, index, self.session.route)
            if self.scenario is None:
                return None, ()
            if mode == 'next':
                seqs = self.scenario.segment_sequences
                if self._next_synth_idx < len(seqs):
                    label, fixes = seqs[self._next_synth_idx]
                    self._next_synth_idx += 1
                    return label, fixes
                return None, ()
            if mode == 'rerecord':
                return None, self.scenario.rerecord_mid_connected
            return None, ()

        def begin_record_next_manual(self, name: str = ''):
            try:
                self.session.begin_record_next(name=name)
                self.refresh()
            except ValueError as error:
                self._report_error(error)

        def begin_rerecord_manual(self, index: int | None = None):
            try:
                idx = self._selected_segment if index is None else index
                self.session.begin_rerecord_segment(idx)
                self.refresh()
            except ValueError as error:
                self._report_error(error)

        def feed_recording_fixes(self, fixes):
            try:
                steps = self.session.feed_fixes(fixes)
                self.refresh()
                return steps
            except ValueError as error:
                self._report_error(error)
                return []

        def record_next_segment(self):
            try:
                label, fixes = self._next_synthetic_batch('next')
                self.session.begin_record_next(name=label or '')
                if fixes:
                    self.session.feed_fixes(fixes)
                    self.session.finish_record()
                    self._selected_segment = len(self.session.route.segments) - 1
                self.refresh()
                self.route_changed.emit()
            except ValueError as error:
                self._report_error(error)

        def rerecord_selected_segment(self):
            if self.session.route is None or not self.session.route.segments:
                self._report_error(ValueError('当前没有可重录的轨迹段'))
                return
            idx = self._selected_segment if 0 <= self._selected_segment < len(self.session.route.segments) else 0
            try:
                label, fixes = self._next_synthetic_batch('rerecord', idx)
                self.session.begin_rerecord_segment(idx, name=label)
                if fixes:
                    self.session.feed_fixes(fixes)
                    self.session.finish_record()
                    self._selected_segment = idx
                self.refresh()
                self.route_changed.emit()
            except ValueError as error:
                self._report_error(error)

        def finish_recording(self):
            try:
                idx = self.session.rerecord_index
                self.session.finish_record()
                if self.session.route and self.session.route.segments:
                    self._selected_segment = (
                        idx if idx is not None else len(self.session.route.segments) - 1
                    )
                self.refresh()
                self.route_changed.emit()
            except ValueError as error:
                self._report_error(error)

        def cancel_action(self):
            self.session.cancel()
            if self.session.route and self._selected_segment >= len(self.session.route.segments):
                self._selected_segment = len(self.session.route.segments) - 1
            self.refresh()
            self.route_changed.emit()

        def toggle_preview(self):
            try:
                if self.session.mode == 'previewing':
                    self.session.stop_preview()
                else:
                    self.session.start_preview()
                self.refresh()
            except ValueError as error:
                self._report_error(error)

        def step_preview(self, delta: int):
            try:
                self.session.step_preview(delta)
                self.refresh()
            except ValueError as error:
                self._report_error(error)

        def save_current_route(self):
            try:
                if self.session.route is not None:
                    typed = self.name_input.text().strip()
                    if typed and typed != self.session.route.name:
                        self.session.route = replace(self.session.route, name=typed)
                self.session.save()
                self.refresh_file_list()
                self.refresh()
                self.route_changed.emit()
            except ValueError as error:
                self._report_error(error)

        def save_as_route(self):
            try:
                target = self.save_as_input.text().strip()
                if not target:
                    raise ValueError('请输入另存文件名')
                self.session.save_as(target)
                self.refresh_file_list()
                self.refresh()
                self.route_changed.emit()
            except ValueError as error:
                self._report_error(error)

        def open_selected_route(self):
            filename = self.route_selector.currentText().strip()
            if not filename:
                self._report_error(ValueError('没有可打开的已保存路线'))
                return
            self.open_route_file(filename)

        def open_route_file(self, filename: str):
            try:
                loaded = self.session.open_route(filename)
                self.name_input.setText(loaded.name)
                self._selected_segment = 0 if loaded.segments else -1
                self.refresh_file_list()
                self.refresh()
                self.route_changed.emit()
            except ValueError as error:
                self._report_error(error)

        def reopen_current_route(self):
            try:
                loaded = self.session.reopen()
                self.name_input.setText(loaded.name)
                self._selected_segment = 0 if loaded.segments else -1
                self.refresh()
                self.route_changed.emit()
            except ValueError as error:
                self._report_error(error)

        def _selected_action_key(self) -> str:
            idx = self.stop_action_combo.currentIndex()
            return SUPPORTED_STOP_ACTIONS[idx] if 0 <= idx < len(SUPPORTED_STOP_ACTIONS) else 'waypoint'

        def add_stop_from_form(self):
            try:
                route = self.session.route
                if route is None:
                    raise ValueError('请先新建或打开路线')
                name = self.stop_name_input.text().strip() or f'停靠点 {len(route.stops) + 1}'
                seg_id = None
                pt_idx = None
                anchor = route.end_point
                if 0 <= self._selected_segment < len(route.segments):
                    seg = route.segments[self._selected_segment]
                    seg_id = seg.segment_id
                    if seg.points:
                        pt_idx = len(seg.points) // 2
                        anchor = seg.points[pt_idx]
                self.session.add_stop(
                    name=name,
                    action=self._selected_action_key(),
                    u=anchor.u,
                    v=anchor.v,
                    segment_id=seg_id,
                    point_index=pt_idx,
                    heading=anchor.heading,
                    note=self.stop_note_input.text().strip(),
                )
                self.refresh()
                self.route_changed.emit()
            except ValueError as error:
                self._report_error(error)

        def update_selected_stop(self):
            row = self.stop_list.currentRow()
            if self.session.route is None or not 0 <= row < len(self.session.route.stops):
                self._report_error(ValueError('请先选中要修改的停靠点'))
                return
            stop = self.session.route.stops[row]
            try:
                name = self.stop_name_input.text().strip() or stop.name
                self.session.update_stop(
                    stop.stop_id,
                    name=name,
                    action=self._selected_action_key(),
                    note=self.stop_note_input.text().strip(),
                )
                self.refresh()
                self.route_changed.emit()
            except ValueError as error:
                self._report_error(error)

        def delete_selected_stop(self):
            row = self.stop_list.currentRow()
            if self.session.route is None or not 0 <= row < len(self.session.route.stops):
                self._report_error(ValueError('请先选中要删除的停靠点'))
                return
            stop = self.session.route.stops[row]
            try:
                self.session.delete_stop(stop.stop_id)
                self.refresh()
                self.route_changed.emit()
            except ValueError as error:
                self._report_error(error)

        def _on_segment_selected(self, row: int):
            self._selected_segment = row
            self._sync_canvas()

        def _on_stop_selected(self, row: int):
            if self.session.route is None or not 0 <= row < len(self.session.route.stops):
                return
            stop = self.session.route.stops[row]
            self.stop_name_input.setText(stop.name)
            self.stop_note_input.setText(stop.note)
            if stop.action in SUPPORTED_STOP_ACTIONS:
                self.stop_action_combo.setCurrentIndex(SUPPORTED_STOP_ACTIONS.index(stop.action))

        def _sync_canvas(self):
            route = self.session.route
            links = self.session.links() if route is not None else ()
            rec = self.session.active_recorder
            rec_pts = tuple(rec.points) if rec is not None else ()
            paused_reason = rec.paused_reason if (rec is not None and rec.paused) else ''
            preview_frame = None
            if self.session.mode == 'previewing' and route is not None:
                frames = self.session.preview_frames()
                if frames:
                    idx = max(0, min(self.session.preview_index, len(frames) - 1))
                    preview_frame = frames[idx]
            self.canvas.sync(route, links, self._selected_segment, rec_pts, paused_reason, preview_frame)

        def refresh(self):
            route = self.session.route
            recording = self.session.recording
            has_route = route is not None

            self.finish_record_button.setEnabled(recording)
            self.record_next_button.setEnabled(has_route and not recording)
            self.rerecord_button.setEnabled(has_route and not recording and bool(route.segments))
            self.preview_button.setEnabled(has_route and not recording)
            self.preview_prev_button.setEnabled(self.session.mode == 'previewing')
            self.preview_next_button.setEnabled(self.session.mode == 'previewing')
            self.save_button.setEnabled(has_route and not recording)
            self.save_as_button.setEnabled(has_route and not recording)
            self.reopen_button.setEnabled(bool(self.session.current_file))
            self.preview_button.setText('退出预览' if self.session.mode == 'previewing' else '预览')

            if route is None:
                self.meta_label.setText('未加载路线 · 请点击「新建」或打开已保存的路线')
                self.segment_list.clear()
                self.stop_list.clear()
                self.diagnostic_label.setText('暂无诊断')
            else:
                res = route.resource
                traversable = self.session.traversable()
                state_text = '可离线回放（连续）' if traversable else '存在断段或不兼容（禁止试走）'
                self.meta_label.setText(
                    f'路线：{route.name} | 版本 v{route.schema_version} | 坐标 {res.coord_version}\n'
                    f'资源：{res.resource_id} | 区域：{res.region_id} | 楼层：{res.floor} | 状态：{state_text}'
                )
                links = self.session.links()
                broken_ids = {lk.to_segment_id for lk in links if not lk.connected} | {
                    lk.from_segment_id for lk in links if not lk.connected and lk.from_segment_id is not None
                }

                self.segment_list.blockSignals(True)
                self.segment_list.clear()
                for idx, seg in enumerate(route.segments):
                    flag = '中断' if seg.interrupted else ('断开' if seg.segment_id in broken_ids else '已连接')
                    text = f'{idx + 1}. {seg.name or seg.segment_id} · {len(seg.points)} 点 · {seg.length_px:.1f}px [{flag}]'
                    self.segment_list.addItem(QListWidgetItem(text))
                if 0 <= self._selected_segment < len(route.segments):
                    self.segment_list.setCurrentRow(self._selected_segment)
                self.segment_list.blockSignals(False)

                prev_stop_row = self.stop_list.currentRow()
                self.stop_list.blockSignals(True)
                self.stop_list.clear()
                for st in route.stops:
                    action_label = STOP_ACTION_LABELS.get(st.action, st.action)
                    self.stop_list.addItem(QListWidgetItem(f'{st.name}（{action_label}） ({st.u:.1f}, {st.v:.1f})'))
                if 0 <= prev_stop_row < len(route.stops):
                    self.stop_list.setCurrentRow(prev_stop_row)
                self.stop_list.blockSignals(False)

                diags = self.session.diagnostics()
                if not diags:
                    self.diagnostic_label.setText('全部连接与版本校验通过（离线可回放，不含个人进度）')
                else:
                    lines = [f'[{"错误" if d.severity == "error" else "提示"}] {d.message}' for d in diags]
                    self.diagnostic_label.setText('\n'.join(lines))

            self.status_label.setText(self.session.last_status)
            self._sync_canvas()

    return RouteEditorPage(parent)


def _resolve_routes_dir(config_folder=None):
    """确定离线自定义路线的本地保存目录，不读取地图资料库，不依赖游戏或设备。"""
    from pathlib import Path

    if config_folder:
        return Path(config_folder) / 'routes'
    try:
        from ok import og
        cfg = getattr(og, 'config', None)
        if isinstance(cfg, dict) and cfg.get('config_folder'):
            return Path(cfg['config_folder']) / 'routes'
    except Exception:
        pass
    return None


def build_desktop_page(*, config_folder=None, parent=None):
    """桌面主窗口的延迟加载入口（#388）。

    只在用户首次点开「路线编辑」页时构造离线路线会话与合成样例，不启动游戏、不连接设备、
    不接管键鼠，也不导入任何大世界定位算法（geo/locate/pack/replay）。没有定位资源时仍可完整编辑与保存。
    """
    from src.daily_flow.modules.exploration.route import RouteStore
    from src.daily_flow.modules.exploration.route_recorder import (
        RouteEditorSession,
        synthetic_backtrack_scenario,
    )

    routes_dir = _resolve_routes_dir(config_folder)
    store = RouteStore(routes_dir)
    scenario = synthetic_backtrack_scenario()
    session = RouteEditorSession(
        store,
        expected_coord_version=scenario.resource.coord_version,
        expected_resource_id=scenario.resource.resource_id,
    )
    return build_page(session, scenario=scenario, parent=parent)
