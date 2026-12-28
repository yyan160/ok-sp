"""日常方案只处理配置副本和临时文件，不导入 OK，不连接游戏。"""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from src.daily_flow import daily_order as order, daily_presets as presets


BUDGET = '本轮精力预算（0仅单场）'
RESERVE = '预留精力（0不预留）'
LOCAL_ONLY = {
    '允许消耗精力领奖': False, '自动执行授权': False, '体力药上限（每次运行，0不用）': 0,
    '礼物不够就去买': False, '最多花多少古董币': 1000, '领取次数': 0, '自动领取宝箱奖励': False,
    'UID': 'private-id', 'token': 'private-token', '路径': 'private-path',
    '待核验记录': ['private-record'], '今日进度': {'mail': 'private-result'},
}


def settings():
    enabled = {'estate', 'mail', 'extra_bounty'}
    return {**deepcopy(LOCAL_ONLY), **{key: ident in enabled for ident, key in order.KEYS.items()},
            order.KEY: [], '总超时（秒）': 600, '保存执行报告': True,
            '历练目标': '日常筹备', '日常筹备': '实战锻炼', '潜质探索': '请选择副本',
            BUDGET: 180, RESERVE: 30, '领取倍率': '单倍（30精力）'}


class PresetTests(TestCase):
    def setUp(self):
        show = patch.object(order, 'shown', True)
        show.start()
        self.addCleanup(show.stop)

    def test_capture_only_whitelisted_fields_and_stable_ids(self):
        config = settings()
        original = deepcopy(config)
        data = presets.capture(config)
        self.assertEqual(config, original)
        self.assertEqual(set(data), {'schema', 'order', 'enabled', 'options'})
        self.assertEqual(data['schema'], 1)
        self.assertEqual(data['order'], list(order.KEYS))
        self.assertCountEqual(data['enabled'], ['estate', 'mail', 'extra_bounty'])
        self.assertEqual(data['options'], dict(group='日常筹备', target='实战锻炼',
                                               budget=180, reserve=30, rate=1, timeout=600, report=True))
        config.update({'允许消耗精力领奖': True, '自动执行授权': True, '礼物不够就去买': True,
                       '体力药上限（每次运行，0不用）': 5, '领取次数': 3, '自动领取宝箱奖励': True})
        self.assertEqual(presets.capture(config), data)
        summary = presets.preview(data)
        self.assertIn('邮件', summary)
        self.assertNotIn('private-', summary)

    def test_old_plan_keeps_its_own_dungeon_and_saved_choices_round_trip(self):
        from src.daily_flow import consumption_plan as cp
        config = settings()
        old = presets.capture(config)
        self.assertIn('实战锻炼', presets.preview(old))
        # 旧方案没选副本的，按新默认值打培养目标
        empty = dict(old, options={**old['options'], 'target': presets.training_options.CHOOSE})
        self.assertIn('按培养目标（仅当前危情等级）', presets.preview(empty))
        config.update({cp.GOAL: False, cp.ONLY: False})
        self.assertEqual([presets.changes(config, empty, order.KEYS)[key] for key in (cp.GOAL, cp.ONLY)], [True, True])
        for goal, only in ((False, False), (False, True), (True, False), (True, True)):
            config.update({cp.GOAL: goal, cp.ONLY: only, cp.RATE: cp.RATE_AUTO, '自动历练': True})
            saved = presets.capture(config)
            self.assertEqual('实战锻炼' in presets.preview(saved), not goal)
            self.assertEqual('全部材料' in presets.preview(saved), goal and not only)
            config.update(presets.changes(config, old, order.KEYS))
            self.assertEqual((config[cp.GOAL], config[cp.ONLY]), (False, True))
            config.update(presets.changes(config, saved, order.KEYS))
            self.assertEqual((config[cp.GOAL], config[cp.ONLY], config[cp.RATE]), (goal, only, cp.RATE_AUTO))
            self.assertIs(config[cp.ALLOW], False)
        for key in ('goal', 'only'):
            with self.assertRaises(ValueError):
                presets.validate(dict(saved, options={**saved['options'], key: 1}))

    def test_old_plan_after_the_upgrade_keeps_the_list_of_this_machine(self):
        """升级时因为列过清单而没开培养目标的，再套用旧方案也不能打开。"""
        from src.daily_flow import consumption_plan as cp
        from src.tasks.DailyUnifiedTask import migrate_config
        target = next(iter(cp.TRAIN_TARGETS))
        lists = {cp.MODE_COUNT: {cp.TRAIN_COUNT_PLAN_KEY: cp.training_count_to_config(((target, 60),))},
                 cp.MODE_ALL: {cp.TRAIN_ALL_PLAN_KEY: json.dumps([{'target': target}])}}
        for mode in (cp.MODE_COUNT, cp.MODE_ALL):
            for filled in (True, False):
                with self.subTest(mode=mode, filled=filled):
                    raw = {**settings(), '自动历练': True, cp.TRAIN_MODE_KEY: mode, cp.ALLOW: True,
                           presets.training.TARGET: '日常筹备', '日常筹备': presets.training_options.CHOOSE,
                           **(lists[mode] if filled else {})}
                    config = {**raw, cp.GOAL: True, cp.ONLY: True}
                    old = presets.capture(raw)
                    self.assertNotIn('goal', old['options'])
                    migrate_config(dict(raw), config)
                    keep = filled or mode == cp.MODE_COUNT
                    self.assertIs(config[cp.GOAL], not keep)
                    text = presets.target_text(old, config)
                    self.assertEqual(text, f'按本机的{mode}清单' if keep else '按培养目标（仅当前危情等级）')
                    config.update(presets.changes(config, old, order.KEYS))
                    self.assertEqual((config[cp.GOAL], config[cp.ONLY], config[cp.ALLOW]), (not keep, True, True))
                    self.assertEqual(config[cp.TRAIN_MODE_KEY], mode)
                    # 方案里明确存了开关的，照方案来
                    for goal, only in ((True, False), (False, True)):
                        new = dict(old, options={**old['options'], 'goal': goal, 'only': only})
                        config.update(presets.changes(config, new, order.KEYS))
                        self.assertEqual((config[cp.GOAL], config[cp.ONLY], config[cp.ALLOW]), (goal, only, True))
                        self.assertEqual(presets.target_text(new, config).startswith('按培养目标（全部材料）'), goal)

    def test_goal_and_topup_round_trip_without_granting_resource_use(self):
        from src.daily_flow import consumption_plan as cp, roam_topup as top
        config = settings()
        config.update({**top.DEFAULTS, top.ENABLED_KEY: True, top.IDLE: True, top.ENERGY: True,
                       cp.AUTO: True, cp.GOAL: True, cp.ONLY: True, cp.RATE_KEY: cp.RATE_AUTO})
        saved = presets.capture(config)
        self.assertEqual(saved['options']['rate'], 3)
        config.update({cp.GOAL: False, cp.ONLY: False, top.ENABLED_KEY: False,
                       top.ENERGY: False, top.IDLE: False, cp.RATE_KEY: cp.SINGLE})
        config.update(presets.changes(config, saved, order.KEYS))
        self.assertEqual((config[cp.GOAL], config[cp.ONLY], config[top.ENABLED_KEY]), (True, True, True))
        self.assertEqual(config[cp.RATE_KEY], cp.RATE_AUTO)
        self.assertFalse(config[top.ENERGY] or config[top.IDLE] or config[cp.ALLOW])
        for name in ('goal', 'only', 'energy', 'idle'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                presets.validate(dict(saved, options={**saved['options'], name: 1}))
        del saved['options']['idle']
        with self.assertRaises(ValueError):
            presets.validate(saved)

    def test_existing_config_without_presets_is_not_rewritten(self):
        config = settings()
        del config[order.KEY]
        for key in order.EXTRAS.values():
            del config[key]
        config['日常筹备'] = '请选择副本'
        config[BUDGET] = 0
        original = deepcopy(config)
        data = presets.capture(config)
        presets.validate(data)
        self.assertEqual(config, original)
        self.assertEqual(data['order'], list(order.KEYS))
        self.assertCountEqual(data['enabled'], ['estate', 'mail'])
        self.assertEqual(data['options']['target'], '请选择副本')
        self.assertEqual(data['options']['budget'], 0)
        self.assertIn('单场', presets.preview(data))

    def test_two_plans_switch_back_without_changing_permissions(self):
        config = settings()
        first = presets.capture(config)
        other = settings()
        other.update({'城市地产': False, '自动历练': True, '历练目标': '潜质探索', '潜质探索': '燃烧实验',
                      '领取倍率': '双倍（60精力）', BUDGET: 240, RESERVE: 60, '总超时（秒）': 900,
                      '保存执行报告': False, '咖啡工坊': True})
        order.save(other, ['自动悬赏', '邮件', '自动历练', '咖啡工坊', *order.DEFAULT])
        second = presets.capture(other)
        self.assertEqual(second['options'], dict(group='潜质探索', target='燃烧实验',
                                                budget=240, reserve=60, rate=2, timeout=900, report=False))
        self.assertEqual(second['enabled'], ['mail', 'training', 'extra_bounty', 'extra_coffee'])
        for data in (second, first):
            original = deepcopy(config)
            updates = presets.changes(config, data, set(order.KEYS))
            self.assertEqual(config, original)
            self.assertFalse(set(updates).intersection(LOCAL_ONLY))
            config.update(updates)
            self.assertEqual(presets.capture(config), data)
            for key, value in LOCAL_ONLY.items():
                self.assertEqual(config[key], value)
        self.assertEqual(order.arranged(config), list(order.DEFAULT))

    def test_original_interface_preserves_saved_order_but_uses_default(self):
        config = settings()
        saved = order.save(config, ['邮件', *order.DEFAULT])
        data = presets.capture(config)
        self.assertNotEqual(saved, list(order.DEFAULT))
        with patch.object(order, 'shown', False):
            self.assertEqual(order.arranged(config), list(order.DEFAULT))
            self.assertEqual(presets.capture(config), data)

    def test_unavailable_enabled_extra_is_not_silently_ignored(self):
        config = settings()
        data = presets.capture(config)
        config['自动悬赏'] = False
        original = deepcopy(config)
        with self.assertRaises(ValueError):
            presets.changes(config, data, set(order.KEYS) - {'extra_bounty'})
        self.assertEqual(config, original)

    def test_unknown_task_can_be_previewed_but_not_applied(self):
        config = settings()
        data = presets.capture(config)
        data['order'].append('extra_new')
        data['enabled'].append('extra_new')
        self.assertIn('extra_new', presets.preview(data))
        with self.assertRaises(ValueError):
            presets.changes(config, data, set(order.KEYS))

    def test_invalid_payload_and_unsafe_options_are_rejected(self):
        data = presets.capture(settings())
        for key, value in [('schema', 2), ('schema', True), ('order', 'mail'),
                           ('enabled', ['mail', 'mail']), ('enabled', [1]), ('enabled', [['mail']]),
                           ('order', data['order'] + ['mail']), ('order', data['order'] + ['../mail']),
                           ('order', [key for key in data['order'] if key != 'mail']),
                           ('options', None), ('token', 'private-token')]:
            with self.subTest(field=key, value=value):
                self.assertRaises(ValueError, presets.validate, dict(data, **{key: value}))
        for key, value in [('budget', True), ('budget', -1), ('budget', 481), ('reserve', 241),
                           ('report', 1), ('rate', 0), ('rate', True), ('timeout', 59), ('timeout', 3601),
                           ('group', 'unknown'), ('target', '燃烧实验'), ('允许消耗精力领奖', True)]:
            with self.subTest(option=key, value=value):
                options = dict(data['options'], **{key: value})
                self.assertRaises(ValueError, presets.validate, dict(data, options=options))


class PresetStoreTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'daily_presets.json'
        self.store = presets.Store(self.path)
        self.data = presets.capture(settings())

    def test_create_copy_rename_delete_and_restart(self):
        self.assertEqual(self.store.load(), {})
        self.store.save_copy('工作日', self.data)
        reopened = presets.Store(self.path)
        reopened.save_copy('周末', reopened.load()['工作日'])
        reopened.rename('周末', '休息日')
        self.assertEqual(self.store.load(), {'工作日': self.data, '休息日': self.data})
        reopened.delete('工作日')
        self.assertEqual(presets.Store(self.path).load(), {'休息日': self.data})

    def test_reject_duplicate_names_and_bad_data_without_overwriting(self):
        self.store.save_copy('工作日', self.data)
        self.store.save_copy('周末', self.data)
        original = self.path.read_bytes()
        for name in ('', '   ', '工作日', ' 工作日 ', '含\n换行', '过长' * 17):
            with self.subTest(name=name):
                self.assertRaises(ValueError, self.store.save_copy, name, self.data)
        self.assertRaises(ValueError, self.store.rename, '周末', '工作日')
        self.assertRaises(ValueError, self.store.save_copy, '其他', dict(self.data, schema=99))
        self.assertEqual(self.path.read_bytes(), original)

    def test_invalid_rename_cannot_delete_the_plan(self):
        self.store.save_copy('周末', self.data)
        self.assertRaises(ValueError, self.store.rename, '周末', None)
        self.assertEqual(self.store.load(), {'周末': self.data})

    def test_stale_edit_does_not_change_newer_plan(self):
        self.store.save_copy('工作日', self.data)
        updated = deepcopy(self.data)
        updated['options']['timeout'] = 1800
        presets.Store(self.path).edit('工作日', data=updated, expected=self.data)
        with self.assertRaises(ValueError):
            self.store.edit('工作日', new_name='已修改', expected=self.data)
        self.assertEqual(self.store.load(), {'工作日': updated})

    def test_damaged_file_is_not_reset(self):
        plan = json.dumps(self.data)
        for bad in ('{"broken":', '{"old":' + plan + ',"old":' + plan + '}',
                    '{"old":{"schema":1,' + plan[1:] + '}', '[]', '{"old":{"schema":99}}'):
            with self.subTest(content=bad[:24]):
                self.path.write_bytes(bad.encode())
                self.assertRaises(ValueError, self.store.load)
                self.assertRaises(ValueError, self.store.save_copy, '工作日', self.data)
                self.assertEqual(self.path.read_bytes(), bad.encode())

    def test_failed_replace_keeps_original_and_cleans_temp(self):
        self.store.save_copy('工作日', self.data)
        original = self.path.read_bytes()
        with patch('os.replace', side_effect=PermissionError('locked')):
            self.assertRaises(OSError, self.store.rename, '工作日', '新名字')
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_another_edit_during_save_blocks_replace(self):
        self.store.save_copy('工作日', self.data)
        first = self.store.load()
        self.store.save_copy('周末', self.data)
        newer = self.store.load()
        with patch.object(self.store, 'load', side_effect=[first, newer]):
            with self.assertRaisesRegex(ValueError, '方案列表已经变化'):
                self.store.rename('工作日', '早班')
        self.assertEqual(self.store.load(), newer)
