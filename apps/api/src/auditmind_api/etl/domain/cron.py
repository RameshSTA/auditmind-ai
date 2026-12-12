"""Minimal cron parsing — enough to schedule pipelines, nothing more.

Supports the five-field form ``minute hour day-of-month month day-of-week``
with ``*``, ``*/n``, comma lists, ``a-b`` ranges and ``a-b/n`` steps. This is
deliberately not a full cron implementation (no ``L``/``W``/``#``, no names):
a pipeline schedule that needs those is a sign the schedule belongs in
Airflow, not in this context. Invalid expressions raise ``ValueError``.
"""

from __future__ import annotations

from datetime import datetime, timedelta

_FIELD_RANGES: tuple[tuple[int, int], ...] = (
    (0, 59),  # minute
    (0, 23),  # hour
    (1, 31),  # day of month
    (1, 12),  # month
    (0, 6),  # day of week, 0 = Sunday (7 is also accepted as Sunday)
)


def _parse_field(field: str, low: int, high: int) -> set[int]:
    values: set[int] = set()
    for part in field.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"Empty cron field part in {field!r}.")
        step = 1
        if "/" in part:
            base, step_text = part.split("/", 1)
            try:
                step = int(step_text)
            except ValueError as exc:
                raise ValueError(f"Bad cron step {step_text!r}.") from exc
            if step < 1:
                raise ValueError(f"Bad cron step {step_text!r}.")
        else:
            base = part
        if base == "*":
            start, end = low, high
        elif "-" in base:
            start_text, end_text = base.split("-", 1)
            try:
                start, end = int(start_text), int(end_text)
            except ValueError as exc:
                raise ValueError(f"Bad cron range {base!r}.") from exc
        else:
            try:
                start = end = int(base)
            except ValueError as exc:
                raise ValueError(f"Bad cron value {base!r}.") from exc
            if start == 7 and low == 0 and high == 6:  # Sunday as 7
                start = end = 0
        if start < low or end > high or start > end:
            raise ValueError(f"Cron value {base!r} out of range {low}-{high}.")
        values.update(range(start, end + 1, step))
    return values


def parse_cron(expression: str) -> tuple[set[int], set[int], set[int], set[int], set[int]]:
    """Parse a five-field cron expression into per-field value sets."""
    fields = expression.split()
    if len(fields) != 5:
        raise ValueError(
            f"Cron expression {expression!r} must have exactly 5 fields "
            "(minute hour day-of-month month day-of-week)."
        )
    parsed = tuple(
        _parse_field(field, low, high)
        for field, (low, high) in zip(fields, _FIELD_RANGES, strict=True)
    )
    return (parsed[0], parsed[1], parsed[2], parsed[3], parsed[4])


def next_run(expression: str, from_dt: datetime) -> datetime | None:
    """Next datetime strictly after ``from_dt`` matching ``expression``.

    Returns None when no match occurs within 366 days (e.g. 29 February on a
    non-leap cycle is still found — the window is a full leap cycle plus a day).
    Day-of-month and day-of-week follow the standard cron rule: when both are
    restricted (not ``*``) either may match; when one is ``*`` the other
    decides.
    """
    minutes, hours, doms, months, dows = parse_cron(expression)
    dom_restricted = len(doms) < 31
    dow_restricted = len(dows) < 7
    candidate = (from_dt + timedelta(minutes=1)).replace(second=0, microsecond=0)
    deadline = from_dt + timedelta(days=366)
    while candidate <= deadline:
        # Sunday: Python's weekday() is Mon=0..Sun=6; cron is Sun=0..Sat=6.
        cron_dow = (candidate.weekday() + 1) % 7
        dom_match = candidate.day in doms
        dow_match = cron_dow in dows
        if dom_restricted and dow_restricted:
            day_match = dom_match or dow_match
        elif dom_restricted:
            day_match = dom_match
        elif dow_restricted:
            day_match = dow_match
        else:
            day_match = True
        if (
            candidate.minute in minutes
            and candidate.hour in hours
            and candidate.month in months
            and day_match
        ):
            return candidate
        candidate += timedelta(minutes=1)
    return None
