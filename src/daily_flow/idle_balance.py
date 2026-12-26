"""结算页右上角的空闲行程读数。只读余额，不判定扣减或到账。"""
import re


def read_idle_balance(frame, task):
    # 扣减后的行程在录像中只出现 9 帧，沿用漫游单行识别，跳过整图文字检测。
    answers = task.executor.ocr_lib('default').ocr(frame[40:83, 1736:1842, :3], det=False)[0]
    if not answers or len(answers) != 1:
        return None
    text, score = answers[0]
    match = re.fullmatch(r'([0-9]{1,3})/300', text.strip())
    return int(match[1]) if match and score >= .90 and int(match[1]) <= 300 else None
