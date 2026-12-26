"""领奖阶段与已核验的消耗点数。是否提交、如何确认到账由各玩法判断。"""

NOT_SUBMITTED, PENDING, VERIFIED = '未提交', '已提交待核验', '已核验'


class Claim(int):
    """单次领奖结果。按整数比较时与原接口相同（核验消耗点数），另带阶段和原因供提示。"""

    def __new__(cls, cost, stage, reason=None, text=''):
        value = super().__new__(cls, cost)
        value.stage, value.reason, value.text = stage, reason, text
        return value

    def __reduce__(self):
        # 复制和序列化时保留阶段与原因；默认的 int 归约会丢掉 __new__ 的必需参数。
        return (type(self), (int(self), self.stage, self.reason, self.text))
