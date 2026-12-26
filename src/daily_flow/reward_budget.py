"""活动共享的单笔领取预算检查；每个玩法仍自行核验页面和费用。"""


def claim_allowed(config, budget, cost, *, max_count=10):
    """只认本轮领取次数，禁止旧开关、非整笔余额或超出次数的金额触发消费。"""
    count = config.get('领取次数', 0)
    return (type(count) is int and 1 <= count <= max_count
            and type(budget) is int and 0 < budget <= count * cost and budget % cost == 0)


IDLE_MAX_CLAIMS = 15  # 300 点行程，每笔 20 点。


def idle_limit(config):
    # 速清的部分次数独立保存，旧版隐藏的 15 次不作为部分授权。
    mode = config.get('消耗模式', '全部')
    if mode == '全部':
        return IDLE_MAX_CLAIMS
    count = config.get('部分领取次数')
    if mode == '部分' and type(count) is int and 1 <= count <= IDLE_MAX_CLAIMS:
        return count
    return 0
