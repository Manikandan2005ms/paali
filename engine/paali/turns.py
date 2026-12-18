"""The life of one water turn. Only listed moves are allowed."""

PLANNED, CALLED, ACCEPTED, WATERING, DONE = "PLANNED", "CALLED", "ACCEPTED", "WATERING", "DONE"
DECLINED, NO_REPLY, INTERRUPTED, CANCELLED = "DECLINED", "NO_REPLY", "INTERRUPTED", "CANCELLED"

ALLOWED = {
    PLANNED: {CALLED, CANCELLED},
    CALLED: {CALLED, ACCEPTED, DECLINED, NO_REPLY, CANCELLED},   # CALLED again = buddy
    ACCEPTED: {WATERING, DECLINED, CANCELLED, INTERRUPTED},
    WATERING: {DONE, INTERRUPTED},
    INTERRUPTED: {CALLED, PLANNED, CANCELLED},
    CANCELLED: {PLANNED},
    DONE: set(),
    DECLINED: set(),
    NO_REPLY: set(),
}

FINISHED = {DONE, DECLINED, NO_REPLY}


class IllegalMove(Exception):
    pass


def move(current: str, new: str) -> str:
    if new not in ALLOWED.get(current, set()):
        raise IllegalMove(f"a turn cannot go from {current} to {new}")
    return new
