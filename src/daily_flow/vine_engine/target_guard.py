# silverpalace-auto/target_guard.py @ 4adeadae3c4447825361ec185c0d352c5e1f01ca
# Copyright (c) 2026 Gloaming02 · MIT · licenses/silverpalace-auto-MIT.txt
"""Target verification shared between offline fault injection and the live pilot."""


def confirmed_target(first, read_again, previous=None, full=None, log=None):
    """Use independent frames for a disagreement or a suspicious score change."""
    second = read_again()
    suspect = (first != second or not first or first < 100
               or (previous and (first < previous or first > 8 * previous))
               or (full and full.isdigit() and int(full) != first))
    if not suspect:
        return first
    reads = [read_again() for _ in range(3)]
    if log:
        log('目标复读', first, second, reads)
    for value in reads:
        if value and value >= 100 and reads.count(value) >= 2:
            # An implausible spike needs independent evidence, not just identical crops.
            if previous and value > 8 * previous and str(value) != full:
                return None
            return value
    return None
