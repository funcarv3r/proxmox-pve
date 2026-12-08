"""Hilfsfunktionen für den Backup-Job (Zeitplan, Aufbewahrung)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
import re
from typing import Any

from .const import RETENTION_KEYS, WEEKDAYS

_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
WEEKDAY_SHORT_DE = {
    "mon": "Mo", "tue": "Di", "wed": "Mi", "thu": "Do",
    "fri": "Fr", "sat": "Sa", "sun": "So",
}


@dataclass(slots=True)
class BackupSchedule:
    """Wochentage + Uhrzeit."""

    weekdays: list[str]
    at: time

    def to_calendar_event(self) -> str:
        hhmm = f"{self.at.hour:02d}:{self.at.minute:02d}"
        days = [d for d in WEEKDAYS if d in self.weekdays]
        if len(days) == 7:
            return hhmm
        return f"{','.join(days)} {hhmm}"

    def describe(self) -> str:
        days = [d for d in WEEKDAYS if d in self.weekdays]
        hhmm = f"{self.at.hour:02d}:{self.at.minute:02d}"
        if len(days) == 7:
            return f"täglich {hhmm}"
        return f"{', '.join(WEEKDAY_SHORT_DE[d] for d in days)} {hhmm}"

    def next_run(self, now: datetime) -> datetime | None:
        """Nächster Lauf (Ersatz, falls PVE kein next-run liefert)."""
        for offset in range(8):
            day = now + timedelta(days=offset)
            if WEEKDAYS[day.weekday()] not in self.weekdays:
                continue
            candidate = day.replace(
                hour=self.at.hour, minute=self.at.minute, second=0, microsecond=0
            )
            if candidate > now:
                return candidate
        return None


def _expand_days(part: str) -> list[str] | None:
    days: list[str] = []
    for token in part.split(","):
        token = token.strip()
        if ".." in token:
            start, end = token.split("..", 1)
            if start not in WEEKDAYS or end not in WEEKDAYS:
                return None
            i, j = WEEKDAYS.index(start), WEEKDAYS.index(end)
            rng = WEEKDAYS[i : j + 1] if i <= j else WEEKDAYS[i:] + WEEKDAYS[: j + 1]
            days.extend(rng)
        elif token in WEEKDAYS:
            days.append(token)
        else:
            return None
    return [d for d in WEEKDAYS if d in days]


def parse_schedule(schedule: str | None) -> BackupSchedule | None:
    """Einfache PVE-Kalenderereignisse lesen: '02:30', 'sat 02:00', 'mon..fri 21:00'."""
    if not schedule:
        return None
    parts = schedule.strip().lower().split()
    if len(parts) == 1:
        days, clock = list(WEEKDAYS), parts[0]
    elif len(parts) == 2:
        days, clock = _expand_days(parts[0]), parts[1]
    else:
        return None
    match = _TIME_RE.match(clock)
    if not days or not match:
        return None
    hour, minute = int(match[1]), int(match[2])
    if hour > 23 or minute > 59:
        return None
    return BackupSchedule(days, time(hour, minute))


def parse_retention(value: str | dict[str, Any] | None) -> dict[str, int]:
    """'keep-last=3,keep-weekly=4' -> {'keep-last': 3, 'keep-weekly': 4}."""
    if isinstance(value, dict):
        value = ",".join(f"{k}={v}" for k, v in value.items())
    result: dict[str, int] = {}
    for part in (value or "").split(","):
        if "=" not in part:
            continue
        key, _, num = part.partition("=")
        key = key.strip()
        if key in RETENTION_KEYS:
            try:
                result[key] = int(num)
            except ValueError:
                continue
    return result


def format_retention(values: dict[str, int]) -> str:
    parts = [f"{k}={int(values[k])}" for k in RETENTION_KEYS if int(values.get(k) or 0) > 0]
    return ",".join(parts) if parts else "keep-all=1"


def describe_retention(values: dict[str, int]) -> str:
    labels = {
        "keep-last": "letzte",
        "keep-daily": "täglich",
        "keep-weekly": "wöchentlich",
        "keep-monthly": "monatlich",
        "keep-yearly": "jährlich",
    }
    parts = [f"{labels[k]} {values[k]}" for k in RETENTION_KEYS if values.get(k)]
    return ", ".join(parts) if parts else "alle behalten"


@dataclass(slots=True)
class BackupJob:
    """Ein Backup-Job aus /cluster/backup."""

    id: str
    enabled: bool
    storage: str | None
    schedule_raw: str
    schedule: BackupSchedule | None
    all_guests: bool
    vmids: list[int]
    mode: str
    retention: dict[str, int]
    next_run: int | None
    comment: str
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> BackupJob:
        vmid = str(data.get("vmid") or "")
        return cls(
            id=str(data.get("id")),
            enabled=str(data.get("enabled", 1)) not in ("0", "False", "false"),
            storage=data.get("storage"),
            schedule_raw=str(data.get("schedule") or ""),
            schedule=parse_schedule(data.get("schedule")),
            all_guests=str(data.get("all", 0)) in ("1", "True", "true"),
            vmids=[int(v) for v in vmid.split(",") if v.strip().isdigit()],
            mode=str(data.get("mode") or "snapshot"),
            retention=parse_retention(data.get("prune-backups")),
            next_run=data.get("next-run"),
            comment=str(data.get("comment") or ""),
            raw=data,
        )

    def guests_text(self, names: dict[int, str]) -> str:
        if self.all_guests:
            return "alle"
        return ", ".join(f"{v} ({names.get(v, '?')})" for v in self.vmids)
