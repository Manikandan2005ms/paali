"""Night time. Minutes are counted from 12:00 noon on the evening date, so a
whole night is one rising number: 17:00 -> 300, 00:00 -> 720, 07:00 -> 1140."""

from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def to_min(hhmm: str) -> int:
    hours, minutes = (int(part) for part in hhmm.split(":"))
    if not (0 <= hours < 24 and 0 <= minutes < 60):
        raise ValueError(f"bad time {hhmm!r}")
    total = hours * 60 + minutes - 720
    return total + 1440 if total < 0 else total


def to_hhmm(minute: int) -> str:
    total = (minute + 720) % 1440
    return f"{total // 60:02d}:{total % 60:02d}"


def now_ist() -> datetime:
    return datetime.now(IST)


def evening_date(moment: datetime) -> str:
    """The date a night belongs to. Before noon it is still last evening's night."""
    return (moment - timedelta(hours=12)).date().isoformat()
