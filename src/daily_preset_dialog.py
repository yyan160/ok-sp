"""新版一键日常的本地方案管理。预览与应用都读取当前任务自己的设置。"""
from dataclasses import dataclass, field
from html import escape
from pathlib import Path

from src import start_queue, task_settings
from src.daily_flow import daily_order, daily_presets as plans, extras, roam_topup
from src.daily_flow.modules import energy_refill, gift_plan, training_run as training


def busy(task):
    from ok import og
    from ok.ui.qt.tasks.tasks_page import task_active
    controller = getattr(og.app, 'start_controller', None)
    return (task_active(task) or task.running or task.paused or getattr(controller, 'starting', False)
            or start_queue.busy(task.executor))


def _spending(config, others):
    """这里只读现有开关。不根据方案替玩家决定购买、用药或领奖。"""
    warnings = []
    if roam_topup.enabled(config) and any(roam_topup.preview(config)):
        warnings.append(roam_topup.preview_text(config))
    if config.get(training.training_options.AUTO) and config.get(training.ALLOW):
        warnings.append(training.estimate(config, daily=True).text())
        if config.get(energy_refill.LIMIT):
            warnings.append(f'本机允许使用体力药，最多 {config[energy_refill.LIMIT]} 个。')
    if config.get(gift_plan.ENABLED):
        gift = gift_plan.settings(config)
        if gift is None:
            raise ValueError('本机送礼设置无效，请先检查每日送礼')
        count = len(gift.only) if gift.only else gift.people
        spend = '只使用库存'
        if gift.buy:
            limit = f'上限 {gift.limit}' if gift.limit else '未设上限'
            spend = f'不足时可买，古董币{limit}，预留 {gift.reserve}'
        warnings.append(f'每日送礼 · {count} 人，每人 {gift.each} 件，{spend}。')
    for name, other in others.items():
        if not config.get(name) or other is None:
            continue
        settings = other.config
        if name == '速清空闲行程':
            mode = '全部可用行程' if settings.get('消耗模式') == '全部' else f"最多 {settings.get('部分领取次数')} 次"
            warnings.append(f'速清空闲行程 · {mode}，每次消耗 20 点。')
        elif name == '希尔伯特旅馆' and settings.get('自动领取宝箱奖励'):
            mode = '四层速刷' if settings.get('四层速刷') else '完整挑战'
            warnings.append(f"旅馆 · {mode} {settings.get('刷取次数', 1)} 轮，自动领取宝箱"
                            f"（{settings.get('领奖倍率')}），消耗精力。")
        elif settings.get('领取次数'):
            warnings.append(f"{name}按本机设置领取 {settings['领取次数']} 次，消耗空闲行程。")
    return tuple(warnings)


@dataclass(frozen=True)
class Review:
    patch: dict
    lines: tuple
    warnings: tuple
    # 仅在预览窗口存活期间比对本机参数，不随方案保存或分享。
    local: tuple = field(repr=False)


def review(task, data):
    current = plans.capture(task.config)
    others = {key: extras.task_of(task, key) for key in extras.TASKS}
    available = {i for i, key in daily_order.KEYS.items()
                 if key in task.config and (key not in others or others[key] is not None)}
    changes = plans.changes(task.config, data, available)
    before, after = plans.selected(current), plans.selected(data)
    lines = [('当前顺序', ' → '.join(before) or '未勾选'), ('应用后', ' → '.join(after) or '未勾选')]
    for label, keys in [('新增', [k for k in after if k not in before]),
                        ('取消', [k for k in before if k not in after])]:
        if keys:
            lines.append((label, '、'.join(keys)))
    def diff(key, show=str):
        old, new = current['options'][key], data['options'][key]
        return show(new) if old == new else f'{show(old)} → {show(new)}'

    old, new = plans.target_text(current, task.config), plans.target_text(data, task.config)
    lines.append(('历练目标', new if old == new else f'{old} → {new}'))
    lines.append(('精力设置', ' · '.join((
        diff('rate', lambda n: plans.RATES[n].split('（')[0]),
        '预算 ' + diff('budget', lambda n: str(n) if n else '仅单场'),
        '预留 ' + diff('reserve')))))
    lines.append(('运行设置', '超时 ' + diff('timeout') + ' 秒 · ' +
                  diff('report', lambda on: '保存执行报告' if on else '不保存执行报告')))
    merged = {**task.config, **changes}
    if roam_topup.enabled(merged) or roam_topup.enabled(task.config):
        ways = [label for key, label in roam_topup.LABELS.items() if key in roam_topup.allowed(merged)]
        lines.append(('足迹自动补满', '、'.join(ways) or '不补满'))
    if merged.get(training.training_options.AUTO) and not merged.get(training.ALLOW):
        lines.append(('历练授权', '本机未允许消耗精力，保持关闭。'))
    # 预览文案只展示部分参数。相同的人数也可能换了名单，确认前仍要拦住。
    keys = ('领取次数', '消耗模式', '部分领取次数', '自动领取宝箱奖励', '领奖倍率', '刷取次数', '四层速刷')
    local = (gift_plan.settings(merged) if merged.get(gift_plan.ENABLED) else None,
             {name: tuple(other.config.get(k) for k in keys) for name, other in others.items()
              if merged.get(name) and other is not None})
    return Review(changes, tuple(lines), _spending(merged, others), local)


def apply(task, data, shown, confirmed):
    config = task.config
    path = Path(config.config_file)
    original = {k: v for k, v in config.items() if k != task_settings.ADVANCED}

    def check():
        if busy(task):
            raise ValueError('启动、运行、暂停或排队时不能切换方案')
        if review(task, data) != shown:
            raise ValueError('任务或设置已变动，请重新预览后确认')
        plans.check_current_file(path, original)

    check()
    if shown.warnings and not confirmed:
        raise ValueError('请先核对本机消耗设置')
    # 仅提交本次计算的白名单差异。OK Config 逐键保存会留下半套方案。
    if not all(config.validate(key, value) for key, value in shown.patch.items()):
        raise ValueError('任务设置校验失败，未应用')
    plans.write_json(path, {**original, **shown.patch}, check)
    dict.update(config, shown.patch)


def show_presets(desk):
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLineEdit, QSizePolicy, QTextBrowser
    from ok.ui.qt.kit import Button, ComboBox, Dialog, Label, theme

    task = desk.task
    if busy(task):
        desk.hint('请先结束任务，再切换方案')
        return
    desk.close_sheet(True)
    store = plans.Store(Path(task.config.config_file).with_name('daily_presets.json'))

    def note(error):
        return '读写失败，请检查配置目录权限和文件占用。' if isinstance(error, OSError) else str(error)

    class Manager(Dialog):
        def __init__(self):
            super().__init__(desk, '日常方案', ok_text='应用方案', cancel_text='关闭', width=600)
            self.setObjectName('dailyPresets')
            self.combo = ComboBox()
            self.combo.setAccessibleName('已存方案')
            self.combo.setMinimumWidth(110)
            self.combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            self.combo.currentIndexChanged.connect(self.present)
            top = QHBoxLayout()
            top.addWidget(self.combo, 1)
            self.create = Button('保存当前为新方案')
            self.create.clicked.connect(lambda: self.manage('新建'))
            top.addWidget(self.create)
            self.body.addLayout(top)
            tools = QHBoxLayout()
            self.actions = {}
            for title in ('用当前设置覆盖', '复制', '重命名', '删除'):
                button = Button(title, variant='subtle', size='small')
                button.clicked.connect(lambda _=False, action=title: self.manage(action))
                self.actions[title] = button
                tools.addWidget(button)
            tools.addStretch(1)
            self.body.addLayout(tools)
            self.summary = QTextBrowser()
            self.summary.setAccessibleName('方案差异与用量')
            self.summary.setOpenLinks(False)
            self.summary.setFixedHeight(max(110, min(244, self.window().height()-345)))
            self.body.addWidget(self.summary)
            self.warning = QCheckBox('我已核对本机的消耗设置')
            self.warning.toggled.connect(self.ready)
            self.body.addWidget(self.warning)
            self.status = Label('', 'secondary', word_wrap=True)
            self.status.setTextFormat(Qt.PlainText)
            self.body.addWidget(self.status)

        def refresh(self, name=None):
            self.items = store.load()
            self.combo.blockSignals(True)
            self.combo.clear()
            self.combo.addItems(list(self.items))
            if name in self.items:
                self.combo.setCurrentText(name)
            elif self.items:
                current = plans.capture(task.config)
                for candidate, data in self.items.items():
                    if current == data:
                        self.combo.setCurrentText(candidate)
                        break
            self.combo.blockSignals(False)
            self.present()

        def present(self):
            self.shown = None
            self.warning.setChecked(False)
            self.warning.hide()
            name = self.combo.currentText()
            self.combo.setEnabled(bool(name))
            for button in self.actions.values():
                button.setEnabled(bool(name))
            if not name:
                self.summary.setPlainText('还没有方案。先在一键日常中选好任务和顺序，再点「保存当前为新方案」。')
                self.status.setText('方案保存在本机，不包含账号、消费授权和运行进度。')
            else:
                try:
                    self.shown = review(task, self.items[name])
                except ValueError as exc:
                    self.summary.setPlainText(str(exc))
                    self.status.setText('当前配置未修改。')
                else:
                    lines = []
                    if self.shown.warnings:
                        color = theme.color('warning').name()
                        lines.append(f'<b style="color:{color}">请核对本机消耗</b><br>' +
                                     '<br>'.join(escape(s) for s in self.shown.warnings))
                        self.warning.setVisible(bool(self.shown.patch))
                    for label, text in self.shown.lines:
                        lines.append(f'<b>{escape(label)}</b>　{escape(text)}')
                    self.summary.setHtml(''.join(f'<p style="margin: 0 0 8px">{line}</p>' for line in lines))
                    self.summary.verticalScrollBar().setValue(0)
                    self.status.setText('仅切换清单和日常参数，保留本机授权和独立任务设置，不启动任务。'
                                        if self.shown.patch else '当前设置与此方案一致。')
            self.ready()
            if self.isVisible():
                self._fit()

        def ready(self):
            self.ok_button.setEnabled(bool(self.shown and self.shown.patch and
                                           (not self.shown.warnings or self.warning.isChecked())))

        def manage(self, action):
            name = self.combo.currentText()
            item = self.items.get(name)
            saving = action in ('新建', '复制', '重命名')
            prompt = {'删除': f'删除「{name}」？当前任务设置不受影响。',
                      '用当前设置覆盖': f'用当前勾选、顺序和日常参数替换「{name}」？'}.get(action, '方案名称（最多 32 字）')
            dialog = Dialog(self, action+'方案' if action != '用当前设置覆盖' else '覆盖方案',
                            prompt, ok_text='保存' if saving else ('确认删除' if action == '删除' else '确认覆盖'),
                            cancel_text='取消', danger=not saving)
            dialog.message_label.setTextFormat(Qt.PlainText)
            if saving:
                edit = QLineEdit()
                edit.setAccessibleName('方案名称')
                edit.setPlaceholderText('例如 工作日、周末、只领奖')
                edit.setText(name if action == '重命名' else name+' 副本' if action == '复制' else '')
                dialog.body.addWidget(edit)
                edit.selectAll()
                dialog.ok_button.setEnabled(bool(edit.text().strip()))
                edit.textChanged.connect(lambda s: dialog.ok_button.setEnabled(bool(s.strip())))
                QTimer.singleShot(0, edit.setFocus)
            try:
                if not dialog.exec():
                    return
                if busy(task) or task is not desk.task:
                    raise ValueError('任务状态已变动，请结束任务后再试')
                if action == '删除':
                    store.delete(name, expected=item)
                    name = None
                elif action == '用当前设置覆盖':
                    store.edit(name, data=plans.capture(task.config), expected=item)
                elif action == '重命名':
                    name = store.edit(name, new_name=edit.text(), expected=item)
                else:
                    name = store.save_copy(edit.text(), item if action == '复制' else plans.capture(task.config))
                self.refresh(name)
            except (ValueError, OSError) as exc:
                self.status.setText(note(exc))
                self._fit()
            finally:
                dialog.deleteLater()

        def validate(self):
            if not self.shown or not self.ok_button.isEnabled():
                return False
            try:
                name = self.combo.currentText()
                if task is not desk.task or store.load().get(name) != self.items[name]:
                    raise ValueError('方案已变化，请重新打开')
                apply(task, self.items[name], self.shown, self.warning.isChecked())
                return True
            except (ValueError, OSError) as exc:
                self.present()
                self.status.setText(note(exc))
                self._fit()
                return False

    dialog = Manager()
    try:
        dialog.refresh()
        if dialog.exec():
            desk.reload()
            desk.hint('已应用「' + dialog.combo.currentText() + '」')
    except (ValueError, OSError) as exc:
        desk.hint(note(exc))
    finally:
        dialog.deleteLater()
