"""邮件领奖入口。"""
from src.daily_flow.modules.mail_reader import (
    replace, words_from_boxes, read_mail_crops, _TITLE, _ASSET, _SINGLE, _ALL, unique_hit,
    parse_mail, read_mail_snapshot,
)
from src.daily_flow.modules.reward_types import MAIL, Snapshot, Target
from src.daily_flow.modules.free_rewards import FreeReward


class MailModule(FreeReward):
    module_id, title, config_key, order = 'mail', '邮件', '邮件', 30
    mode, page, claim_key = 'mail', MAIL, 'mail_claim'
    review_key = 'mail_all'

    def before_claim(self, before):
        if before.payload == ('all_ready',):
            return '邮件领取全部'

    def open_review(self, current, goto, match):
        return goto(current, 'mail_entry', {MAIL}) if current.target('mail_entry') else current

    def review_reason(self, view, match):
        # 按钮又亮可能是新邮件。单封邮件的附件也没有长期可比的编号。
        if view.payload == ('all_done',) and not view.target('mail_all'):
            return '邮箱的「领取全部」已变灰，没有待领附件，按已领取处理'

    def decision(self, before):
        if len(before.payload) != 3:
            return 'unknown'
        if before.payload[0] == 'done':
            return 'skip'  # only current opened attachment, NOT all mail
        return 'claim' if before.payload[0] == 'ready' and before.target(self.claim_key) else 'unknown'

    def verified(self, before, after):
        # Visual continuity only, not a persistent message ID. No list traversal.
        return (after.page == MAIL and len(before.payload) == 3 and
                before.payload[0] == 'ready' and
                after.payload == ('done', *before.payload[1:]))
