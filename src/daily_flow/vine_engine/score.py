# silverpalace-auto/score.py @ cb9afc49b2a3a82a46810cbf821d21b014a68244，低位 A 移植自 7cd3ef67f7c02a5281394c2884bd3b68eac5b937
# Copyright (c) 2026 Gloaming02 · MIT · licenses/silverpalace-auto-MIT.txt
"""SilverPalace recording-based hand solver. Python 3.10+, no dependencies."""
from collections import Counter
# Level 1. Two pair inferred from lv2 minus upgrade. Names follow the recording.
BASE = dict(zip("族中秘闻 四家族 三二互证 同族 连环 三方 双发 成对 散证".split(),
 [(100,10),(80,8),(60,6),(50,6),(40,4),(40,3),(40,2),(30,2),(10,1)]))
RANKS="23456789TJQKA"
def parse(hand):
    cards=hand.upper().replace('10','T').split()
    if not 1<=len(cards)<=12 or any(len(c)!=2 or c[0] not in RANKS or c[1] not in 'MRSF' for c in cards):
        raise ValueError("例 AM AR KM KR 10M 9R 8M 7R，M月 R玫瑰 S雪 F绿")
    return cards

def classify(cards):
    counts=Counter(c[0] for c in cards)
    v=[RANKS.index(c[0]) for c in cards]
    flush=len(cards)==5 and len({c[1] for c in cards})==1
    straight=len(cards)==5 and len(counts)==5 and (max(v)-min(v)==4 or set(v)=={0,1,2,3,12})
    kind=sorted(counts.values(),reverse=True)
    if straight and flush:return '族中秘闻'
    if kind[0]==4:return '四家族'
    if kind==[3,2]:return '三二互证'
    if flush:return '同族'
    if straight:return '连环'
    if kind[0]==3:return '三方'
    if kind[:2]==[2,2]:return '双发'
    if kind[0]==2:return '成对'
    if kind[0]==5:raise ValueError('五张相同点数未验证')
    return '散证'
