"""日常项目名称、默认顺序和结果提示。只放执行与报告共用的数据。"""

# 模块 → 它在一键日常里的开关，按默认的先后写。历练模块自己的 config_key 是目标下拉框，开关另有其名。
MODULES = {'estate': '城市地产', 'estate_assist': '地产协助', 'mail': '邮件',
           'reputation': '声望奖励', 'achievement': '成就奖励', 'weekly_review': '自动重案回顾',
           'training': '自动历练',
           'gift': '每日送礼', 'roam': '城中漫游/足迹', 'detective': '侦探行令'}
# 日常做完以后接着跑的单独任务（extras.py）：开关就用任务名，总排在日常项目后面
EXTRAS = {'extra_coffee': '咖啡工坊', 'extra_idle': '速清空闲行程', 'extra_vine': '红藤秘弈',
          'extra_street': '自动刷狼人', 'extra_hotel': '希尔伯特旅馆', 'extra_bounty': '自动悬赏'}
DAILY = tuple(MODULES.values())
DEFAULT = (*DAILY, *EXTRAS.values())
KEYS = {**MODULES, **EXTRAS}

EXTRA_SCOPES = {key: key.removeprefix('extra_') for key in EXTRAS}
EXTRA_SCOPES['extra_idle'] = 'coffee'  # 速清和咖啡工坊用同一份领奖记录
CLAIM_LOCKS = {'extra_hotel': 'coffee'}  # 日常接着领旅馆宝箱前，还要等咖啡那笔核清
UNCLAIMED = '停在还没领的结算页，先处理这一笔'

# 行令结算生成这条提示，报告在已完成时也要保留它。
WEEKLY_FULL = '已达本周经验上限，下周刷新后再领'
