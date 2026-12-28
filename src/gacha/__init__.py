"""抽卡总结：一键读取游戏里的「破幕记录」，只存在本机，在「抽卡总结」页显示。

importer 打开破幕记录逐页认字，sheets 核对并拼成一个卡池，records 合并和保存，stats 统计，page 是界面。
只看画面、用键鼠操作；不读游戏文件，不联网。
"""
TITLE = '抽卡总结'
PROGRESS = '抽卡导入'  # 导入任务写进度，停止说明读取同一项。

# 没导入成功时给玩家看的话：出了什么事、该怎么做。在游戏里停下的原因由任务另给（见 src/tasks/GachaTask.py）。
PROBLEMS = {
    'start': ('没有连上游戏', '打开游戏进到大世界，再点「一键导入」。'),
    'busy': ('有别的任务正在运行', '等它做完或停下，再点「一键导入」。'),
    'empty': ('破幕记录里还没有内容', '刚抽完的要过一小时左右才查得到。'),
    'damaged': ('存在电脑上的记录读不出来', '文件在 configs\\gacha 里，已原样保留。'),
    'disk': ('记录没能存下来', '检查磁盘空间后再点「一键导入」。'),
    'kept': ('这份记录没能删掉', '关掉正在用这个文件的程序，再删一次。'),
    'stopped': ('已取消导入', '读完的卡池已经存好。'),
}


class GachaError(Exception):
    """problem 是 PROBLEMS 里的一项。"""

    def __init__(self, kind):
        self.kind, self.problem = kind, PROBLEMS[kind]
        super().__init__(self.problem[0])
