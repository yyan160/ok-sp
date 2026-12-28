"""红藤本局进度。只供估分和选购，不代替待核验记录或消费授权。"""
from collections import Counter
from contextlib import suppress
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re

from src.daily_flow.modules.vine_plan import read_round
from src.daily_flow.modules.vine_rules import VALUES
from src.daily_flow.modules.vine_shop import _clues
from src.daily_flow.modules.vine_shop_goods import stock
from src.daily_flow.vine_engine.market import LAGER

PATH = Path('configs/vine-resume.json')


def _digest(data):
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False).encode('utf8')
    return sha256(raw).hexdigest()


def _load(path):
    try:
        if path.stat().st_size > 32768:
            return None
        data = json.loads(path.read_text(encoding='utf8'))
        if isinstance(data, dict) and data.get('version') == 1 and data.pop('digest', None) == _digest(data):
            return data
    except (OSError, ValueError, RecursionError):
        return None


def _table(frame, task):
    # 牌桌上只取带名称的文字，不把手牌张数、剩余次数等裸数字当成库存或等级。
    words = task.ocr(frame=frame, threshold=.82, log=False, screenshot=False)
    text = ' '.join(''.join(w.name.split()) for w in words or ()).replace('／', '/')
    pairs = re.findall(r'知情者 *([0-9]) */ *([1-9])(?![0-9])', text)
    held = tuple(map(int, pairs[0])) if len(pairs) == 1 and pairs[0][0] <= pairs[0][1] else None
    levels = re.findall('(' + '|'.join(VALUES) + r') *([1-9][0-9]?) *级', text)
    # 商店里「下一回合」后面紧跟着牌堆的「52/52」，不是回合数。
    rounds = re.findall(r'(?<!下一)回合 *[0-9]+ */ *[0-9]+', text)
    number = read_round(rounds[0].replace(' ', '')) if len(rounds) == 1 else None
    return number, held, levels


def _levels_match(levels, shown):
    for kind, number in shown:
        base, mult = VALUES[kind]
        blue, red = next(row[1:] for row in LAGER.values() if row[0] == kind)
        n = int(number) - 1
        if tuple(levels.get(kind, VALUES[kind])) != (base + n*blue, mult + n*red):
            return False
    return True


class Record:
    def __init__(self, path=PATH):
        self.path = path
        self.old = _load(path)
        self.page = self.round = None
        self.plays = self.discards = self.score = None

    def clear(self):
        self.old = None
        with suppress(OSError):
            self.path.unlink(missing_ok=True)

    def save(self, strategy, **more):
        data = dict(version=1, page=self.page, round=self.round, role=strategy.role,
                    target=strategy.target, score=self.score, plays=self.plays, discards=self.discards,
                    money=strategy.money, stock=strategy.stock, knowers=strategy.knowers,
                    levels=strategy.latest_levels, played=strategy.played, seen=strategy.seen,
                    shape=strategy.round_shape, base_hand=strategy.base_hand_obs,
                    refreshes=strategy.refreshes, sold=strategy.sold, **more)
        data['digest'] = _digest(data)
        tmp = self.path.with_suffix('.tmp')
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf8')
            tmp.replace(self.path)
        except OSError:
            with suppress(OSError):
                tmp.unlink(missing_ok=True)

    def _matches(self, strategy, shown):
        old = self.old
        if not old or not old['round'] or not strategy.stock or not self.round:
            return False
        now, total = map(int, self.round.split('/'))
        saved, previous_total = map(int, old['round'].split('/'))
        if (total != previous_total or now - saved not in (0, 1)
                or list(strategy.stock) != old['stock'] or len(old['knowers']) > strategy.stock[0]
                or strategy.role and old['role'] and strategy.role != old['role']
                or not _levels_match(old['levels'], shown)):
            return False
        gained = 0 if strategy.money is None else strategy.money-old['money'] if old['money'] is not None else -1
        if old['page'] in ('won', 'pending') and (self.page == 'shop' and now == saved
                                                  or self.page == 'hand' and now == saved+1 and self.score == 0):
            # 这家店和下一回合都要赢下来才到得了，多出来的线索是胜利奖励。
            return 0 <= gained <= 30 and (self.page == 'hand' or strategy.money is not None)
        if gained:
            return False
        # 上一次只记到出牌前，不能拿旧成长值接另一手。待确认的那一手，次数正好少了一次才算数；次数没变可能还在计分。
        if old['page'] in ('hand', 'pending'):
            done = old['page'] == 'pending'
            return (self.page == 'hand' and now == saved and strategy.target == old['target']
                    and self.plays == old['plays']-done and self.discards == old['discards']
                    and (self.score >= old['score'] if done else self.score == old['score']))
        if self.page == 'shop':
            # 又过了一整回合才到下一家店，期间的出牌没有回执。
            return now == saved and strategy.money is not None
        return now == saved + 1 and self.score == 0

    def _maybe_same(self, strategy):
        """商店页不显示第几回合。余额和人数对得上也可能是另一局，不恢复，只把记录留到下一回合再核对。"""
        old = self.old
        if not old or self.round or not strategy.stock or strategy.money is None or old['money'] is None:
            return False
        gained = strategy.money-old['money']
        return (list(strategy.stock) == old['stock']
                and (gained == 0 if old['page'] == 'shop' else old['page'] in ('won', 'pending') and 0 <= gained <= 30))

    def _restore(self, strategy, task, shown=()):
        if self._matches(strategy, shown):
            old = self.old
            hand = old.get('after', old)
            strategy.round = self.round
            strategy.role = strategy.role or old['role']
            strategy.money = old['money'] if strategy.money is None else strategy.money
            strategy.knowers = hand['knowers']
            strategy.latest_levels = {k: tuple(v) for k, v in old['levels'].items()}
            strategy.played = Counter(hand['played'])
            if old['page'] == 'pending' and (self.page == 'shop' or self.round != old['round']):
                strategy.won_round(old['discards'])
            strategy.round_shape = tuple(old['shape']) if old['shape'] else None
            raw_base = old.get('base_hand')
            if type(raw_base) is int and 1 <= raw_base <= 12:
                strategy.base_hand_obs = raw_base
                strategy.base_hand_uncertain = False
            else:
                strategy.base_hand_obs = None
                strategy.base_hand_uncertain = any(k.get('name') == '特权' for k in strategy.knowers)
            if self.page == 'shop':
                strategy.refreshes = old['refreshes']
                strategy.sold = old['sold']
                strategy.target = old['target']
                self.plays, self.discards = old['plays'], old['discards']
            elif self.round == old['round']:
                strategy.seen = hand['seen']
            task.info_set('红藤续局', f'回合 {strategy.round}，恢复 {len(strategy.knowers)} 名知情者、'
                                   f'{len(strategy.latest_levels)} 种牌型升级')
        elif self.old:
            task.info_set('红藤续局', '画面与记录未核对上，按当前画面继续')
        self.old = None

    def hand(self, strategy, frame, task, plays, discards, score):
        self.page = 'hand'
        self.round = strategy.round
        self.plays, self.discards, self.score = plays, discards, score
        if self.old or strategy.stock is None or not strategy.round:
            number, held, shown = _table(frame, task)
            if number and strategy.round and number != strategy.round:
                self.old = None
            self.round = self.round or number
            strategy.stock = held or strategy.stock
            self._restore(strategy, task, shown)

    def submitted(self, strategy, hand):
        # 计分演出开始时，画面可能仍是出牌前的分数和次数。这一手算进去以后的样子另外记着，重启后核对上了再用。
        after = deepcopy(strategy)
        after.receipt(hand, strategy.latest_levels)
        self.page = 'pending'
        self.save(strategy, after=dict(knowers=after.knowers, played=after.played, seen=after.seen))

    def receipt(self, strategy, plays, discards, score):
        self.plays, self.discards, self.score = plays, discards, score
        self.page = 'won' if score is None else 'hand'
        self.save(strategy)

    def shop(self, strategy, frame, task, number):
        self.page = 'shop'
        strategy.money = _clues(frame, task)
        held = stock(frame, task, 'white')
        if not number or not held:
            other, count, _ = _table(frame, task)
            if (other and number and other != number) or (count and held and count != held):
                self.old = None
            number, held = number or other, held or count
        # 只有核对上旧局时，才把商店读出的回合交给购物策略。
        self.round, strategy.stock = number, held
        if self._maybe_same(strategy):
            strategy.hold = True
            task.info_set('红藤续局', '商店里看不到第几回合，这家店先不买卖，下一回合核对后再恢复')
            return
        self._restore(strategy, task)
        self.save(strategy)
