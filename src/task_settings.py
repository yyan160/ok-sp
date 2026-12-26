"""八个手动任务共用的设置布局：首屏常用项加默认收起的「高级设置」。

布局只用 OK 原生 ``sub_configs``：「高级设置」是一个开关，打开时显示其下各项。
``install()`` 在界面上补两件 OK 没有的小事，失败时保持原生行为：
展开或收起只改内存，并按 ``config_tooltip`` 给行加悬停提示。``load()`` 保存时不写「高级设置」，
每次打开都收起。
本模块不在顶层导入 OK 或 Qt。
"""

ADVANCED = '高级设置'
ADVANCED_TIP = '展开或收起不改变任何设置和运行结果；每次打开助手默认收起。'
_MARK = '_ok_sp_task_settings'


def arrange(task, common, advanced, *, descriptions=None, tips=None):
    """把设置排成「常用项 → 高级设置 → 高级项」，未归类的可见项视为错误。

    common、advanced 只列顶层键；某项自身的子项（如分类下的具体副本）跟随父项显示，不必列出。
    """
    config_type = task.config_type
    default = task.default_config
    nested = {key for spec in config_type.values() if isinstance(spec, dict)
              for keys in (spec.get('sub_configs') or {}).values()
              for key in ([keys] if isinstance(keys, str) else keys or ())}
    listed = [*common, *advanced]
    if len(set(listed)) != len(listed) or ADVANCED in listed:
        raise ValueError('设置项重复归类')
    missing = [key for key in listed if key not in default]
    if missing:
        raise ValueError(f'设置项不存在：{missing}')
    if nested & set(listed):
        raise ValueError(f'子项不能再归入首屏或高级设置：{sorted(nested & set(listed))}')
    rest = [key for key in default if key not in listed and key not in nested and key != ADVANCED]
    visible = [key for key in rest if not str(key).startswith('_')
               and not (isinstance(config_type.get(key), dict) and config_type[key].get('hidden'))]
    if visible:
        raise ValueError(f'设置项未归类：{visible}')
    ordered = {key: default[key] for key in common}
    ordered[ADVANCED] = False
    ordered.update((key, default[key]) for key in advanced)
    ordered.update((key, value) for key, value in default.items() if key not in ordered)
    default.clear()
    default.update(ordered)
    config_type[ADVANCED] = {'sub_configs': {True: list(advanced)}}
    task.advanced_keys = tuple(advanced)
    if hasattr(task, 'config_description'):
        task.config_description[ADVANCED] = f'默认收起，含 {len(advanced)} 项。'
        task.config_description.update(descriptions or {})
    task.config_tooltip = {**getattr(task, 'config_tooltip', {}), ADVANCED: ADVANCED_TIP, **(tips or {})}


def collapse(config):
    """只在内存中收起，不写文件。"""
    if config is not None and ADVANCED in config and config.get(ADVANCED) is not False:
        dict.__setitem__(config, ADVANCED, False)


def load(task, load_config, migrate=None, fail_safe=None):
    """迁移旧 json 后交给 OK 加载，「高级设置」只留在内存。

    OK 加载时会丢弃已改名或已删除的旧键并立即写回文件，所以迁移在加载之前、按原始 json 做完，
    并整份原子写回，再交给 OK：任一步中断都只会留下旧文件（下次重做）或已迁移的新文件，
    不会出现「旧键已丢、新值未写」的中间状态。迁移出错时按 fail_safe 写回（如关闭消费授权）后继续加载。
    """
    full = task.default_config
    raw = _read(task) if migrate is not None else None
    if isinstance(raw, dict):
        _migrate(task, raw, migrate, fail_safe, {k: v for k, v in full.items() if k != ADVANCED})
    if ADVANCED in full:
        # 不让 OK 把展开状态写进文件：加载时临时去掉，之后只在内存补回并保持原顺序。
        task.default_config = {k: v for k, v in full.items() if k != ADVANCED}
    try:
        load_config()
    finally:
        task.default_config = full
    config = task.config
    if ADVANCED in full:
        config.default = full
        _keep_off_disk(config)
        values = dict(config)
        dict.clear(config)
        dict.update(config, {k: values.get(k, False) for k in full if k in values or k == ADVANCED})
        dict.update(config, {k: v for k, v in values.items() if k not in full})
    collapse(config)


def _path(task):
    from ok.util.config import Config
    from ok.util.file import get_relative_path
    return get_relative_path(Config.config_folder, f'{type(task).__name__}.json')


def _read(task):
    from ok.util.file import read_json_file
    return read_json_file(_path(task))


def _write(path, data):
    import os
    from ok.util.file import write_json_file
    temporary = f'{path}.migrating'
    write_json_file(temporary, data)
    os.replace(temporary, path)


def _migrate(task, raw, migrate, fail_safe, default):
    """在原始 json 上迁移；有改动才写回。缺失的键先按新默认补齐，与 OK 加载后的结果一致。"""
    log = getattr(task, 'log_info', None)
    merged = {**default, **raw}
    try:
        notes = migrate(raw, merged)
    except Exception as error:
        safe = {**raw, **(fail_safe or {})}
        if safe != raw:
            _write(_path(task), safe)
        task.migration_notes = [f'设置迁移出错（{type(error).__name__}），已按安全值写回']
        warn = getattr(task, 'log_warning', None)
        try:
            if callable(warn):
                warn(task.migration_notes[0], screenshot=False)
        except Exception:
            pass  # 记录失败不影响加载
        return
    if notes:
        _write(_path(task), merged)
        task.migration_notes = notes
        if callable(log):
            log('设置已迁移：' + '；'.join(notes))


def _keep_off_disk(config):
    """保存时去掉「高级设置」；OK 的保存、重置都经过 save_file。"""
    from ok.util.file import write_json_file

    def save_file():
        try:
            write_json_file(config.config_file, {k: v for k, v in config.items() if k != ADVANCED})
        except Exception as error:  # 与 OK 原实现一致：写失败只记录，不打断任务
            from ok.util.config import logger
            logger.error(f'save_file error: {error}')

    config.save_file = save_file


def rename(raw, config, renames):
    """旧键改名。只在新键尚未保存且旧值类型与新默认相同时搬值，否则保持 OK 已补的默认值。"""
    notes = []
    for old, new in renames.items():
        if old in raw and new not in raw and new in config and type(raw[old]) is type(config[new]):
            if config[new] != raw[old]:
                dict.__setitem__(config, new, raw[old])
            notes.append(f'「{old}」改名为「{new}」，保留原值 {raw[old]!r}')
    return notes


def install():
    """给 OK 任务设置表单补悬停提示和不落盘的展开开关。不改 site-packages，失败时保持原生表单。"""
    try:
        from ok.ui.qt.tasks.config_form import ConfigForm
    except Exception:
        return False
    original = ConfigForm._create_config_widget
    if getattr(original, _MARK, False):
        return True

    def create(form, key, value):
        widget = original(form, key, value)
        try:
            decorate(widget, getattr(form, 'task', None), key)
        except Exception:
            pass  # 只是展示增强，不能影响原生表单
        return widget

    setattr(create, _MARK, True)
    ConfigForm._create_config_widget = create
    try:
        name_categories()
    except Exception:
        pass  # 只是分类名称，失败时用 OK 原来的叫法
    return True


CATEGORIES = {'On-demand': '日常与单项', 'Triggers': '实时辅助'}


def name_categories():
    """任务页的两大类用本助手的叫法。"""
    from ok.ui.qt.tasks import tasks_page
    original = tasks_page._t
    tasks_page._t = lambda context, text: (CATEGORIES.get(text) if context == 'TasksPage' else None) or original(context, text)


def install_advanced():
    """原版任务页重建列表时，在两个常规分组后补一个默认收起的分组。"""
    from ok.ui.qt.tasks import tasks_page as base
    from src.task_registry import advanced_task

    original = base.TasksPage._build_filters
    if getattr(original, _MARK, False):
        return

    def build(page):
        original(page)
        tasks = [task for host in page.trigger_tasks if (task := advanced_task(host))]
        section = getattr(page, 'advanced_section', None)
        if not tasks and not section:
            return
        if not section:
            section = page.advanced_section = base.TaskSection('高级', 'bolt')
            page.list_column.addWidget(section)

            def resize(opened):
                section.setFixedHeight(section.header.height() + 2 + (section.content_height() if opened else 0))

            section.toggled.connect(resize)
            section.set_expanded(False)
        rows = []
        for task in tasks:
            row = page._make_row(task, False)
            row._name = task.entry_title
            row.name_label.setText(row._name)
            rows.append(row)
        section.set_rows(rows)
        for row in rows:
            row.show()
        section.setVisible(bool(rows))

    setattr(build, _MARK, True)
    base.TasksPage._build_filters = build


def decorate(widget, task, key):
    tip = (getattr(task, 'config_tooltip', None) or {}).get(key)
    if tip:
        widget.setToolTip(tip)
    if key != ADVANCED or not getattr(task, 'advanced_keys', None):
        return
    config = widget.config
    title = widget.title_label.text()

    def mark(expanded):
        widget.title_label.setText(f'{title} {"▾" if expanded else "▸"}')

    def update_config(value):
        dict.__setitem__(config, key, bool(value))  # 只改内存，不写配置文件
        mark(bool(value))
        widget.value_changed.emit(value)

    native_update = widget.update_value

    def update_value():
        native_update()
        mark(config.get(key) is True)

    widget.update_config = update_config
    widget.update_value = update_value
    mark(config.get(key) is True)
