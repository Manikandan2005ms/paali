"""One pump, many fields.

Choose the set of water turns that saves the most value, each finishing before
its field freezes. Time is counted in *powered* minutes, so power windows and
cuts are handled outside the optimiser.

This is single-machine scheduling to maximise the weight of on-time jobs. Taking
jobs in deadline order and running a knapsack over time is exact: O(n x T).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Job:
    id: str
    minutes: int      # pump time still needed
    deadline: int     # powered minutes from now by which it must finish
    value: float      # rupees saved if it finishes in time


def schedule(jobs, start: int = 0):
    """Return (ids in watering order, total value). `start` is pump time already committed."""
    best = {start: (0.0, ())}   # pump time used -> (value, chosen ids)
    for job in sorted(jobs, key=lambda j: (j.deadline, j.id)):
        if job.minutes <= 0:
            continue
        for used, (value, chosen) in list(best.items()):   # snapshot: each job once
            finish = used + job.minutes
            if finish > job.deadline:
                continue
            candidate = (value + job.value, chosen + (job.id,))
            if finish not in best or candidate[0] > best[finish][0]:
                best[finish] = candidate
    used = max(best, key=lambda t: (best[t][0], -t))
    value, chosen = best[used]
    return list(chosen), value


def powered_segments(windows, outages, after):
    """Powered stretches [(start, end)] from `after`, with outages removed."""
    segments = []
    for start, end in sorted(windows):
        pieces = [(max(start, after), end)]
        for cut_start, cut_end in outages:
            next_pieces = []
            for a, b in pieces:
                if cut_end <= a or cut_start >= b:
                    next_pieces.append((a, b))
                    continue
                if a < cut_start:
                    next_pieces.append((a, cut_start))
                if cut_end < b:
                    next_pieces.append((cut_end, b))
            pieces = next_pieces
        segments.extend((a, b) for a, b in pieces if b > a)
    return segments


def powered_between(segments, until):
    return sum(max(0, min(b, until) - a) for a, b in segments)


def clock_at(segments, offset, is_start):
    """Clock minute at which `offset` powered minutes have passed."""
    for a, b in segments:
        length = b - a
        if offset < length or (not is_start and offset == length):
            return a + offset
        offset -= length
    return segments[-1][1] if segments else 0
