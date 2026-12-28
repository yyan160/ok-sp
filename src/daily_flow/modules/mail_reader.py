"""只读当前打开的邮件附件，不读取列表和正文。"""
from dataclasses import replace
from src.daily import words_from_boxes
from src.mail import read_mail_crops, _TITLE, _ASSET, _SINGLE, _ALL
from src.daily_flow.modules.reward_types import Snapshot, Target
from src.daily_flow.template_match import unique_hit


def parse_mail(words, base, marks, asset_identity, selected):
    def labels(bounds):
        x0, x1, y0, y1 = bounds
        return [w.text for w in words if x0 < w.x < x1 and y0 < w.y < y1]
    if (labels(_TITLE).count('邮件') != 1 or labels(_ASSET).count('邮件附件') != 1
            or labels(_ALL).count('领取全部') != 1 or asset_identity is None or selected is None):
        return Snapshot()
    single = labels(_SINGLE)
    ready = marks['mail_ready'] is not None and marks['asset_ready'] is not None
    done = marks['mail_done'] is not None and marks['asset_done'] is not None
    if (ready and not done and marks['mail_done'] is None and marks['asset_done'] is None
            and single.count('领取') == 1 and '删除' not in single and '领取全部' not in single):
        return replace(base, payload=('ready', asset_identity, selected),
                       targets=base.targets+(Target('mail_claim', marks['mail_ready']),))
    if (done and not ready and marks['mail_ready'] is None and marks['asset_ready'] is None
            and single.count('删除') == 1 and '领取' not in single and '领取全部' not in single):
        return replace(base, payload=('done', asset_identity, selected))
    return Snapshot()


def read_mail_snapshot(frame, task, features, base, hit, profile):
    # 领奖和返回时也只读裁剪区域。
    boxes = list(read_mail_crops(frame, lambda crop: task.ocr(
        frame=crop, threshold=.75, log=False, screenshot=False)))
    words = tuple(words_from_boxes(boxes, frame.shape[1], frame.shape[0]))
    marks = {k: hit(k) for k in ('mail_ready', 'mail_done', 'asset_ready', 'asset_done')}
    identities = [f.name for f in profile.asset_ids if unique_hit(frame, features, f) is not None]
    return parse_mail(words, base, marks, identities[0] if len(identities) == 1 else None,
                      hit('mail_selected'))
