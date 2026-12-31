"""Working-day counting: durations that skip weekends and holidays, for the chosen areas.

Settings (meta "workdays"): {"areas": [...], "holidays": "" | "us", "extra": ["YYYY-MM-DD", ...]}.
Areas not listed count calendar time. A duration counts only the part of each working day
it covers (local time), so Friday noon to Monday noon is one working day.
"""

from datetime import date, datetime, time, timedelta

from . import db

DAY = 86400.0
PRESETS = {"": "None", "us": "United States (federal)"}


def _nth(year, month, weekday, n):
    """The n-th weekday (0 = Monday) of a month; n = -1 for the last one."""
    if n > 0:
        d = date(year, month, 1)
        d += timedelta(days=(weekday - d.weekday()) % 7)
        return d + timedelta(weeks=n - 1)
    d = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d: date) -> date:
    return d - timedelta(days=1) if d.weekday() == 5 else d + timedelta(days=1) if d.weekday() == 6 else d


def us_federal(year: int) -> set[date]:
    days = {
        _observed(date(year, 1, 1)),
        _nth(year, 1, 0, 3),     # Martin Luther King Jr. Day
        _nth(year, 2, 0, 3),     # Washington's Birthday
        _nth(year, 5, 0, -1),    # Memorial Day
        _observed(date(year, 7, 4)),
        _nth(year, 9, 0, 1),     # Labor Day
        _nth(year, 10, 0, 2),    # Columbus Day
        _observed(date(year, 11, 11)),
        _nth(year, 11, 3, 4),    # Thanksgiving
        _observed(date(year, 12, 25)),
    }
    if year >= 2021:
        days.add(_observed(date(year, 6, 19)))  # Juneteenth
    # New Year's Day on a Saturday is observed on Dec 31 of the year before.
    nxt = date(year + 1, 1, 1)
    if nxt.weekday() == 5:
        days.add(date(year, 12, 31))
    return {d for d in days if d.year == year}


class Calendar:
    def __init__(self, cfg: dict):
        self.areas = set(cfg.get("areas") or [])
        self.preset = cfg.get("holidays") or ""
        self.extra = {date.fromisoformat(d) for d in cfg.get("extra") or []}
        self._years: dict[int, set[date]] = {}

    @classmethod
    def load(cls, conn) -> "Calendar":
        return cls(db.settings(conn)["workdays"])

    def applies(self, area: str | None) -> bool:
        return bool(area) and area in self.areas

    def holidays(self, year: int) -> set[date]:
        if year not in self._years:
            self._years[year] = us_federal(year) if self.preset == "us" else set()
        return self._years[year]

    def is_workday(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays(d.year) and d not in self.extra

    def seconds(self, t0: datetime, t1: datetime, area: str | None) -> float:
        """Seconds from t0 to t1; only working-day time when the area counts working days."""
        total = (t1 - t0).total_seconds()
        if total <= 0 or not self.applies(area):
            return max(total, 0.0)
        a, b = t0.astimezone(db.TZ), t1.astimezone(db.TZ)
        out, d = 0.0, a.date()
        while d <= b.date():
            if self.is_workday(d):
                start = datetime.combine(d, time(0), db.TZ)
                end = datetime.combine(d + timedelta(days=1), time(0), db.TZ)
                out += max(0.0, (min(end, b) - max(start, a)).total_seconds())
            d += timedelta(days=1)
        return out

    def days_between(self, d0: date, d1: date, area: str | None) -> int:
        """Whole days from d0 to d1 (as in "updated 3 days ago"), skipping non-working days."""
        if d1 <= d0 or not self.applies(area):
            return (d1 - d0).days
        n, d = 0, d0
        while d < d1:
            d += timedelta(days=1)
            n += self.is_workday(d)
        return n


def check(cfg: dict, areas: list[str]) -> dict:
    """Validate the Settings value."""
    from .items import Invalid
    if not isinstance(cfg, dict):
        raise Invalid("Working days: expected an object.")
    out_areas = [a for a in cfg.get("areas") or [] if isinstance(a, str) and a in areas]
    preset = cfg.get("holidays") or ""
    if preset not in PRESETS:
        raise Invalid(f"Holidays must be one of: {', '.join(repr(p) for p in PRESETS)}.")
    extra = []
    for d in cfg.get("extra") or []:
        try:
            extra.append(date.fromisoformat(str(d).strip()).isoformat())
        except ValueError:
            raise Invalid(f"Not a date (YYYY-MM-DD): {d!r}.") from None
    return {"areas": out_areas, "holidays": preset, "extra": sorted(set(extra))}
