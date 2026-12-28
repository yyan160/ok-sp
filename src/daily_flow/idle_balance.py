"""读取空闲行程和精力的余额与上限，不判定扣减或到账。"""
from src.daily_observation import Balance, parse_balance  # noqa: F401  各玩法从这里取


def read_idle_balance(frame, task):
    # 扣减后的行程在录像中只出现 9 帧，沿用漫游单行识别，跳过整图文字检测。
    answers = task.executor.ocr_lib('default').ocr(frame[40:83, 1736:1842, :3], det=False)[0]
    if not answers or len(answers) != 1:
        return None
    text, score = answers[0]
    return parse_balance(text) if score >= .90 else None
