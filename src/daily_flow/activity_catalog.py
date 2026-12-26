"""活动菜单上的卡片和对应的导航、结算实现。可启动的任务由 task_registry 单独决定。"""
from dataclasses import dataclass
from importlib import import_module


@dataclass(frozen=True)
class Activity:
    label: str
    card: tuple[int, int, int, int]
    art: tuple[int, int, int, int]
    navigation: str
    reward: str
    forward_limit: int = 8
    extra_templates: tuple[str, ...] = ()
    align: bool = False

    def load_navigation(self):
        return import_module('src.daily_flow.modules.' + self.navigation)

    def load_reward(self):
        return import_module('src.daily_flow.modules.' + self.reward)


# 只从表中取模块名，不用外部传来的模式名拼接导入路径。
ACTIVITIES = {
    'coffee': Activity('咖啡工坊', (100, 723, 274, 850), (98, 441, 308, 646),
                       'coffee_nav', 'coffee_reward', align=True,
                       extra_templates=('coffee_enter_hint', 'coffee_enter_key')),
    'vine': Activity('红藤秘弈', (695, 723, 887, 850), (689, 428, 882, 641),
                     'vine_nav', 'vine_reward', forward_limit=12),
}
