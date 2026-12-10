"""
Dates, datetimes and time zones.

Date and datetime strings use one strict format: `YYYY-MM-DD` for dates and
`YYYY-MM-DD[T| ]HH:MM[:SS[.f]]` with an optional `Z` or `±HH:MM` for
datetimes (years 0001-9999, real calendar dates and times only). A value
without an offset, a date (midnight) and an Excel date cell are read as wall
clock time in the time zone of their source (default UTC). Values are
compared as instants, in nanoseconds since 1970-01-01T00:00:00Z.

A local time that does not exist (a DST gap) or exists twice (a DST
overlap) is resolved like `zoneinfo` with `fold=0`: an ambiguous time takes
the earlier offset, a time in a gap takes the offset before the transition
(so it moves forward).
"""

import datetime
import functools
import re
import zoneinfo

DEFAULT_TIMEZONE = "UTC"
NS_PER_SECOND = 1_000_000_000

_DATE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")
_DATETIME = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})[T ]([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.([0-9]{1,9}))?)?"
    r"(Z|[+-][0-9]{2}:[0-9]{2})?"
)
_TZDATA_HINT = (
    "Time zones need the IANA time zone database, which was not found. "
    'Install it with: pip install "nextmv[validation]" (or: pip install tzdata)'
)


def days_from_civil(year: int, month: int, day: int) -> int:
    """Days since 1970-01-01 for a proleptic Gregorian date."""

    year -= month <= 2
    era = (year if year >= 0 else year - 399) // 400
    yoe = year - era * 400
    doy = (153 * (month + (-3 if month > 2 else 9)) + 2) // 5 + day - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468


def civil_from_days(days: int) -> tuple[int, int, int]:
    """(year, month, day) for days since 1970-01-01."""

    days += 719468
    era = (days if days >= 0 else days - 146096) // 146097
    doe = days - era * 146097
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    year = yoe + era * 400
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    day = doy - (153 * mp + 2) // 5 + 1
    month = mp + 3 if mp < 10 else mp - 9
    return year + (month <= 2), month, day


def _days_in_month(year: int, month: int) -> int:
    if month == 2:
        return 29 if year % 4 == 0 and (year % 100 != 0 or year % 400 == 0) else 28
    return 30 if month in (4, 6, 9, 11) else 31


class LocalDateTime:
    """
    A date and time of day, as written or as stored in an Excel cell.

    Parameters
    ----------
    year, month, day, hour, minute, second, nanosecond : int
        The wall clock time.
    offset : int, optional
        The UTC offset in seconds when the value has one; None for local
        time, which is read in the time zone of the source.
    text : str, optional
        The value as written; derived from the fields when not given.
    """

    __slots__ = ("year", "month", "day", "hour", "minute", "second", "nanosecond", "offset", "_text")

    def __init__(
        self,
        year: int,
        month: int,
        day: int,
        hour: int = 0,
        minute: int = 0,
        second: int = 0,
        nanosecond: int = 0,
        offset: int | None = None,
        text: str | None = None,
    ):
        self.year = year
        self.month = month
        self.day = day
        self.hour = hour
        self.minute = minute
        self.second = second
        self.nanosecond = nanosecond
        self.offset = offset
        self._text = text

    @property
    def text(self) -> str:
        """
        The value as written. Without original text: `YYYY-MM-DD` at
        midnight, else `YYYY-MM-DDTHH:MM`, with seconds and a fraction only
        when they are not zero.
        """

        if self._text is not None:
            return self._text
        text = f"{self.year:04d}-{self.month:02d}-{self.day:02d}"
        if self.hour or self.minute or self.second or self.nanosecond or self.offset is not None:
            text += f"T{self.hour:02d}:{self.minute:02d}"
            if self.second or self.nanosecond:
                text += f":{self.second:02d}"
                if self.nanosecond:
                    text += "." + f"{self.nanosecond:09d}".rstrip("0")
            if self.offset is not None:
                text += _format_offset(self.offset)
        return text

    def wall_seconds(self) -> int:
        """Seconds since 1970-01-01T00:00 of the wall clock time."""

        days = days_from_civil(self.year, self.month, self.day)
        return days * 86400 + self.hour * 3600 + self.minute * 60 + self.second

    def instant(self, zone: "Zone") -> int:
        """Nanoseconds since the epoch, reading local time in `zone`."""

        offset = self.offset
        if offset is None:
            offset = zone.offset(self.year, self.month, self.day, self.hour, self.minute, self.second)
        return (self.wall_seconds() - offset) * NS_PER_SECOND + self.nanosecond

    def __repr__(self) -> str:
        return f"LocalDateTime({self.text!r})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, LocalDateTime) and self.text == other.text

    def __hash__(self) -> int:
        return hash(self.text)


def _format_offset(offset: int) -> str:
    if offset == 0:
        return "Z"
    sign = "+" if offset > 0 else "-"
    minutes = abs(offset) // 60
    return f"{sign}{minutes // 60:02d}:{minutes % 60:02d}"


def _valid_date(year: int, month: int, day: int) -> bool:
    return 1 <= year <= 9999 and 1 <= month <= 12 and 1 <= day <= _days_in_month(year, month)


def parse_date(text: str) -> LocalDateTime | None:
    """A `YYYY-MM-DD` date, or None."""

    match = _DATE.fullmatch(text)
    if not match:
        return None
    year, month, day = int(match[1]), int(match[2]), int(match[3])
    if not _valid_date(year, month, day):
        return None
    return LocalDateTime(year, month, day, text=text)


def parse_datetime(text: str) -> LocalDateTime | None:
    """A datetime (`YYYY-MM-DD[T| ]HH:MM[:SS[.f]]` with optional `Z` or `±HH:MM`), or None."""

    match = _DATETIME.fullmatch(text)
    if not match:
        return None
    year, month, day = int(match[1]), int(match[2]), int(match[3])
    hour, minute = int(match[4]), int(match[5])
    second = int(match[6]) if match[6] else 0
    if not _valid_date(year, month, day) or hour > 23 or minute > 59 or second > 59:
        return None
    nanosecond = int(match[7].ljust(9, "0")) if match[7] else 0
    offset = None
    if match[8] == "Z":
        offset = 0
    elif match[8]:
        offset_hours, offset_minutes = int(match[8][1:3]), int(match[8][4:6])
        if offset_hours > 23 or offset_minutes > 59:
            return None
        offset = (1 if match[8][0] == "+" else -1) * (offset_hours * 3600 + offset_minutes * 60)
    return LocalDateTime(year, month, day, hour, minute, second, nanosecond, offset, text=text)


def parse_date_or_datetime(text: str) -> LocalDateTime | None:
    return parse_date(text) or parse_datetime(text)


def from_wall_milliseconds(ms: int) -> LocalDateTime | None:
    """A wall clock time from milliseconds since 1970-01-01T00:00; None outside years 1-9999."""

    days, ms_of_day = divmod(ms, 86400000)
    year, month, day = civil_from_days(days)
    if not 1 <= year <= 9999:
        return None
    hour, rest = divmod(ms_of_day, 3600000)
    minute, rest = divmod(rest, 60000)
    second, millisecond = divmod(rest, 1000)
    return LocalDateTime(year, month, day, hour, minute, second, millisecond * 1_000_000)


class TimeZoneError(ValueError):
    """The time zone name is not an IANA time zone."""


class Zone:
    """
    An IANA time zone.

    Parameters
    ----------
    name : str
        The zone name, e.g. "Europe/Berlin" or "UTC".
    """

    def __init__(self, name: str):
        self.name = name
        self._info = None if name == DEFAULT_TIMEZONE else _zone_info(name)

    @functools.lru_cache(maxsize=4096)  # noqa: B019 (zones are few and live as long as the engine)
    def offset(self, year: int, month: int, day: int, hour: int, minute: int, second: int) -> int:
        """The UTC offset in seconds of a wall clock time (fold=0)."""

        if self._info is None:
            return 0
        local = datetime.datetime(year, month, day, hour, minute, second, tzinfo=self._info)
        return int(local.utcoffset().total_seconds())

    def __repr__(self) -> str:
        return f"Zone({self.name!r})"


@functools.cache
def _available_zones() -> frozenset[str]:
    return frozenset(zoneinfo.available_timezones())


@functools.cache
def _zone_info(name: str) -> zoneinfo.ZoneInfo:
    zones = _available_zones()
    if not zones:
        raise ImportError(_TZDATA_HINT)
    if name not in zones:
        raise TimeZoneError(name)
    try:
        return zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        raise TimeZoneError(name) from None


@functools.cache
def get_zone(name: str) -> Zone:
    """
    The time zone with this name.

    Raises
    ------
    TimeZoneError
        If the name is not an IANA time zone.
    ImportError
        If the time zone database is not installed.
    """

    return Zone(name)


UTC = get_zone(DEFAULT_TIMEZONE)
