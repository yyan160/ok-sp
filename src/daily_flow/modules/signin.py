"""活动签到入口。"""
from src.daily_flow.modules.signin_reader import (
    replace, OPENING_CELLS, REWARD_OVERLAY,
    parse_sign, RECHECKS, RECHECK_GAP, PATIENCE, ENTRY_TEMPLATE, readable, template_loaded, recheck, unread_note,
)
from src.daily_flow.modules.reward_types import SIGN, Snapshot, Target, READY, DONE, WAIT
from src.daily_flow.modules.reward_cycle import RewardModule


class SignInModule(RewardModule):
    module_id, title, config_key, order = 'signin', '活动签到', '活动签到', 20
    mode, page, claim_key = 'signin', SIGN, 'signin_claim'

    def decision(self, before):
        states = before.payload
        if len(states) != 7:
            return 'unknown'
        if READY not in states:
            # All waiting is not proof of today's completion.
            return 'skip' if DONE in states else 'unknown'
        return 'claim' if states.count(READY) == 1 and before.target(self.claim_key) else 'unknown'

    def verified(self, before, after):
        if after.page != SIGN or len(after.payload) != 7 or before.payload.count(READY) != 1:
            return False
        expected = list(before.payload)
        expected[expected.index(READY)] = DONE
        return after.payload == tuple(expected)
