from __future__ import annotations

from datetime import date, datetime
from typing import Any

MONTHS = [
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
]
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def format_number(value: Any) -> str:
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return str(value)


def format_duration(ms: Any) -> str:
    try:
        milliseconds = int(ms or 0)
    except (TypeError, ValueError):
        milliseconds = 0
    minutes = round(milliseconds / 60_000)
    if minutes < 60:
        return f"{minutes} min"
    hours, remainder = divmod(minutes, 60)
    if hours >= 1000:
        return f"{hours:,} h"
    if remainder:
        return f"{hours:,} h {remainder:02d} min"
    return f"{hours:,} h"


def format_duration_compact(ms: Any) -> str:
    try:
        milliseconds = int(ms or 0)
    except (TypeError, ValueError):
        milliseconds = 0
    minutes = round(milliseconds / 60_000)
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60:,} h"


def format_track_duration(ms: Any) -> str:
    try:
        seconds = max(round(int(ms or 0) / 1000), 0)
    except (TypeError, ValueError):
        seconds = 0
    minutes, remainder = divmod(seconds, 60)
    return f"{minutes}:{remainder:02d}"


def format_percent(share: Any) -> str:
    try:
        return f"{float(share) * 100:.1f}%"
    except (TypeError, ValueError):
        return "0.0%"


def format_date(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, datetime):
        return value.strftime("%b %d, %Y")
    if isinstance(value, date):
        return value.strftime("%b %d, %Y")
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return "—"
        try:
            return date.fromisoformat(text[:10]).strftime("%b %d, %Y")
        except ValueError:
            return text
    return str(value)


def format_datetime(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, datetime):
        return value.strftime("%b %d, %Y · %H:%M")
    return str(value)


def weekday_name(index: Any) -> str:
    try:
        position = int(index)
    except (TypeError, ValueError):
        return "—"
    if 0 <= position < 7:
        return WEEKDAYS[position]
    return "—"


def hour_label(hour: Any) -> str:
    try:
        value = int(hour)
    except (TypeError, ValueError):
        return "—"
    if 0 <= value <= 23:
        return f"{value:02d}:00"
    return "—"


def month_name(month: Any) -> str:
    try:
        value = int(month)
    except (TypeError, ValueError):
        return "—"
    if 1 <= value <= 12:
        return MONTHS[value - 1]
    return "—"


def register_filters(env: Any) -> None:
    env.filters.update(
        {
            "number": format_number,
            "duration": format_duration,
            "duration_compact": format_duration_compact,
            "track_duration": format_track_duration,
            "percent": format_percent,
            "date_label": format_date,
            "datetime_label": format_datetime,
            "weekday": weekday_name,
            "hour": hour_label,
            "month": month_name,
        }
    )
    env.globals["MONTHS"] = MONTHS
    env.globals["WEEKDAYS"] = WEEKDAYS
