"""Natural-language parser for future points in time.

Turns input like "in 2h30m", "tomorrow at 5", "next fri 9am EST", "dec 25th",
"quarter to 7 tonight", "eod" or "<t:1767225600:R>" into an aware UTC datetime.

Requires Python 3.11+ (``datetime.UTC``) and the stdlib ``zoneinfo`` database
(``pip install tzdata`` on Windows).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, timezone, tzinfo
from functools import cache
from typing import Literal
from zoneinfo import ZoneInfo, available_timezones

__all__ = ["ParseContext", "ParseError", "ParseResult", "parse", "parse_when"]


class ParseError(ValueError):
    """Raised when text can't be turned into an acceptable future time."""


@dataclass(frozen=True, slots=True)
class ParseContext:
    """Settings that decide how ambiguous input is resolved.

    Args:
        tz: zone that wall-clock input ("5pm", "tomorrow") is read in, unless
            the text names its own zone.
        now: reference instant; defaults to the real current time. Mainly for tests.
        day_first: read "03/04" as 3 April rather than March 4 when either works.
        default_time: time used when only a date is given.
        prefer_future: roll under-specified input (a bare time, a weekday, a
            month and day) forward until it lands in the future.
        max_ahead: results further out than this are rejected.
    """

    tz: tzinfo = UTC
    now: datetime | None = None
    day_first: bool = False
    default_time: time = time(9, 0)
    prefer_future: bool = True
    max_ahead: timedelta = timedelta(days=366 * 5)

    def current(self, tz: tzinfo | None = None) -> datetime:
        """Returns the reference instant as an aware datetime in ``tz`` (default: own zone)."""
        now = self.now or datetime.now(UTC)
        if now.tzinfo is None:
            raise ValueError("ParseContext.now must be timezone-aware")
        return now.astimezone(tz or self.tz)


Kind = Literal["epoch", "iso", "duration", "calendar"]


@dataclass(frozen=True, slots=True)
class ParseResult:
    """A successfully parsed time.

    Attributes:
        when: the instant, in UTC.
        local: the same instant in the zone the input was read in.
        kind: which strategy matched.
        notes: assumptions made along the way, worth echoing back to a user
            ("read 5 as 17:00", "rolled to tomorrow").
    """

    when: datetime
    local: datetime
    kind: Kind
    notes: tuple[str, ...] = ()


_ONES = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
_TENS = {
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}
_NUMBER_WORD_RE = re.compile(
    rf"\b(?:(?P<tens>{'|'.join(_TENS)})(?:[\s-](?P<ones>{'|'.join(_ONES[1:10])}))?"
    rf"|(?P<unit>{'|'.join(_ONES)}))\b"
)


def _words_to_digits(s: str) -> str:
    def sub(m: re.Match[str]) -> str:
        if m["unit"]:
            return str(_ONES.index(m["unit"]))
        return str(_TENS[m["tens"]] + (_ONES.index(m["ones"]) if m["ones"] else 0))

    s = re.sub(r"\ba couple(?: of)?\b", "2", s)
    return _NUMBER_WORD_RE.sub(sub, s)


def _normalize(text: str) -> str:
    """Lowercases and folds Unicode spaces, script digits and number words to ASCII."""
    s = unicodedata.normalize("NFKC", text).strip().lower()
    s = re.sub(r"\d", lambda m: str(int(m[0])), s)
    s = s.replace("’", "'").replace(",", " ")
    s = re.sub(r"[!?]+$|\.$", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return _words_to_digits(s)


_TZ_ABBREVIATIONS = {
    "utc": "UTC",
    "gmt": "UTC",
    "z": "UTC",
    "est": "America/New_York",
    "edt": "America/New_York",
    "et": "America/New_York",
    "cst": "America/Chicago",
    "cdt": "America/Chicago",
    "ct": "America/Chicago",
    "mst": "America/Denver",
    "mdt": "America/Denver",
    "pst": "America/Los_Angeles",
    "pdt": "America/Los_Angeles",
    "pt": "America/Los_Angeles",
    "bst": "Europe/London",
    "cet": "Europe/Paris",
    "cest": "Europe/Paris",
    "eet": "Europe/Athens",
    "eest": "Europe/Athens",
    "msk": "Europe/Moscow",
    "ist": "Asia/Kolkata",
    "jst": "Asia/Tokyo",
    "kst": "Asia/Seoul",
    "aest": "Australia/Sydney",
    "aedt": "Australia/Sydney",
    "nzst": "Pacific/Auckland",
}
_TZ_ABBR_RE = re.compile(
    rf"(?:^|\s)(?:in\s+)?(?P<abbr>{'|'.join(sorted(_TZ_ABBREVIATIONS, key=len, reverse=True))})$"
)
_TZ_OFFSET_RE = re.compile(
    r"\s*(?:(?:utc|gmt)\s*(?P<s1>[+-])(?P<h1>\d{1,2})(?::?(?P<m1>\d{2}))?"
    r"|(?P<s2>[+-])(?P<h2>\d{2}):?(?P<m2>\d{2}))$"
)
_TZ_IANA_RE = re.compile(r"(?:^|\s)(?:in\s+)?(?P<name>[a-z]+/[a-z0-9_+/-]+)$")


@cache
def _iana_lookup() -> dict[str, str]:
    return {name.lower(): name for name in available_timezones()}


def _split_timezone(s: str) -> tuple[str, tzinfo | None]:
    """Strips a trailing zone designator and returns it, if there is one."""
    if m := _TZ_OFFSET_RE.search(s):
        sign = m["s1"] or m["s2"]
        hours, minutes = int(m["h1"] or m["h2"]), int(m["m1"] or m["m2"] or 0)
        if hours > 14 or minutes > 59:
            raise ParseError(f"invalid UTC offset {m[0].strip()!r}")
        offset = timedelta(hours=hours, minutes=minutes) * (1 if sign == "+" else -1)
        return s[: m.start()].strip(), timezone(offset)
    if (m := _TZ_IANA_RE.search(s)) and (name := _iana_lookup().get(m["name"])):
        return s[: m.start()].strip(), ZoneInfo(name)
    if m := _TZ_ABBR_RE.search(s):
        return s[: m.start()].strip(), ZoneInfo(_TZ_ABBREVIATIONS[m["abbr"]])
    return s, None


def _localize(naive: datetime, tz: tzinfo) -> tuple[datetime, list[str]]:
    """Attaches ``tz`` to a wall-clock time, handling DST gaps and overlaps.

    A time inside a spring-forward gap is moved to the real wall time just
    after it, rather than the nonexistent time zoneinfo would otherwise keep.
    """
    aware = naive.replace(tzinfo=tz)
    real = aware.astimezone(UTC).astimezone(tz)
    if real.replace(tzinfo=None) != naive:
        return real, [f"{naive:%H:%M} doesn't exist that day (DST); using {real:%H:%M}"]
    if aware.replace(fold=1).utcoffset() != aware.utcoffset():
        return real, [f"{naive:%H:%M} happens twice that day (DST); using the first"]
    return real, []


def _add_months(d: date, months: int) -> date:
    """Shifts by calendar months, clamping the day ("jan 31" + 1 → "feb 28/29")."""
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    for day in range(d.day, 27, -1):
        try:
            return date(year, month, day)
        except ValueError:
            continue
    return date(year, month, min(d.day, 28))


_DISCORD_RE = re.compile(r"<t:(?P<ts>-?\d+)(?::[tTdDfFR])?>")
_EPOCH_RE = re.compile(r"(?P<ts>\d{10}(?:\.\d+)?|\d{13})")
_ISO_DT_RE = re.compile(r"\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}.*")


def _parse_machine(raw: str, ctx: ParseContext) -> tuple[datetime, Kind] | None:
    """Reads timestamps and ISO datetimes; returns None if ``raw`` is neither."""
    raw = raw.strip()
    if (m := _DISCORD_RE.fullmatch(raw)) or (m := _EPOCH_RE.fullmatch(raw)):
        ts = float(m["ts"])
        if len(m["ts"]) == 13:
            ts /= 1000
        return datetime.fromtimestamp(ts, UTC), "epoch"
    if _ISO_DT_RE.fullmatch(raw):
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt, _ = _localize(dt, ctx.tz)
        return dt, "iso"
    return None


_UNIT_NAMES = {
    "seconds": ("s", "sec", "secs", "second", "seconds"),
    "minutes": ("m", "min", "mins", "minute", "minutes"),
    "hours": ("h", "hr", "hrs", "hour", "hours"),
    "days": ("d", "day", "days"),
    "weeks": ("w", "wk", "wks", "week", "weeks"),
    "months": ("mo", "mos", "month", "months"),
    "years": ("y", "yr", "yrs", "year", "years"),
}
_UNIT_OF = {alias: unit for unit, aliases in _UNIT_NAMES.items() for alias in aliases}
_UNIT_ALT = "|".join(sorted(_UNIT_OF, key=len, reverse=True))
_NEXT_SMALLER = {"hours": "minutes", "minutes": "seconds"}

_TERM_RE = re.compile(
    rf"(?P<n>\d+(?:\.\d+)?|an?|half(?:\s+an?)?)\s*(?P<u>{_UNIT_ALT})(?![a-z])"
    r"(?P<half>\s+and\s+a\s+half)?"
)
_TERM_SEP_RE = re.compile(r"\s*(?:,|\+|\band\b)?\s*")
_DURATION_WRAP_RE = re.compile(
    r"(?:(?:in|after|within)\s+)?(?P<body>.+?)(?:\s+(?:from\s+now|later|hence))?"
)


def _scan_duration(body: str) -> dict[str, float] | None:
    """Sums duration terms per unit, or returns None unless the whole body is terms."""
    body = re.sub(r"\b(\d+)\s+and\s+a\s+half\b", r"\1.5", body)
    amounts: dict[str, float] = {}
    pos, last_unit = 0, None
    while pos < len(body):
        match = _TERM_SEP_RE.match(body, pos)
        if match is None:
            break
        pos = match.end()
        if pos >= len(body):
            break
        m = _TERM_RE.match(body, pos)
        if m is None:
            tail = re.fullmatch(r"(\d{1,2})", body[pos:])
            if tail and last_unit in _NEXT_SMALLER:
                unit = _NEXT_SMALLER[last_unit]
                amounts[unit] = amounts.get(unit, 0) + int(tail[1])
                break
            return None
        n = m["n"]
        value = 0.5 if n.startswith("half") else 1.0 if n in ("a", "an") else float(n)
        if m["half"]:
            value += 0.5
        last_unit = _UNIT_OF[m["u"]]
        amounts[last_unit] = amounts.get(last_unit, 0) + value
        pos = m.end()
    return amounts or None


def _parse_duration(
    s: str, ctx: ParseContext, tz: tzinfo
) -> tuple[datetime, list[str]] | None:
    """Resolves a relative duration; returns None if ``s`` isn't one."""
    m = _DURATION_WRAP_RE.fullmatch(s)
    if not m or not (amounts := _scan_duration(m["body"])):
        return None

    for unit in ("months", "years"):
        if amounts.get(unit, 0) % 1:
            raise ParseError(
                f"fractional {unit} are ambiguous; use days or weeks instead"
            )

    whole_days = amounts.get("days", 0) + 7 * amounts.get("weeks", 0)
    exact = timedelta(
        days=whole_days % 1,
        hours=amounts.get("hours", 0),
        minutes=amounts.get("minutes", 0),
        seconds=amounts.get("seconds", 0),
    )
    now = ctx.current(tz)
    months = int(amounts.get("months", 0)) + 12 * int(amounts.get("years", 0))
    target_day = _add_months(now.date(), months) + timedelta(days=int(whole_days))
    notes: list[str] = []
    if target_day != now.date():
        wall = datetime.combine(target_day, now.time())
        anchored, notes = _localize(wall, tz)
    else:
        anchored = now
    return anchored + exact, notes


Meridiem = Literal["24h", "am", "pm", "either"]
DateKind = Literal["none", "fixed", "weekday", "day_of_month", "month_day"]

_MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}
_MONTH_ALT = "|".join(sorted(_MONTHS, key=len, reverse=True))
_WEEKDAYS = {
    "mon": 0,
    "monday": 0,
    "tue": 1,
    "tues": 1,
    "tuesday": 1,
    "wed": 2,
    "wednesday": 2,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "thursday": 3,
    "fri": 4,
    "friday": 4,
    "sat": 5,
    "saturday": 5,
    "sun": 6,
    "sunday": 6,
}
_WEEKDAY_ALT = "|".join(sorted(_WEEKDAYS, key=len, reverse=True))
_PERIODS: dict[str, tuple[Meridiem, int]] = {
    "morning": ("am", 9),
    "afternoon": ("pm", 15),
    "evening": ("pm", 19),
    "night": ("pm", 21),
}
_AMPM = r"(?P<ap>[ap])\.?m?\.?(?![a-z])"

_AT_HOUR_RE = re.compile(r"(?:\bat\s*|@\s*)(?P<h>\d{1,2})(?P<m>\d{2})?(?=\s|$)")
_OCLOCK_RE = re.compile(r"\b(?P<h>\d{1,2})\s*o'?\s?clock\b")
_FILLER_RE = re.compile(r"\b(?:at|on|by|the|of|this|in|around|about|for)\b|@")
_RANGE_SHORTHANDS = [
    (re.compile(r"\b(?:end of (?:the )?day|cob|close of business)\b"), "eod"),
    (re.compile(r"\bend of (?:the )?week\b"), "eow"),
]

_EOD_RE = re.compile(r"\beod\b")
_EOW_RE = re.compile(r"\beow\b")
_TONIGHT_RE = re.compile(r"\b(?:tonight|tonite)\b")
_NOON_RE = re.compile(r"\b(?:noon|midday)\b")
_MIDNIGHT_RE = re.compile(r"\bmidnight\b")
_CLOCK_PHRASE_RE = re.compile(
    r"\b(?P<q>half|quarter|\d{1,2})(?:\s+min(?:ute)?s?)?\s+(?P<dir>past|after|to|till|til|before)"
    rf"\s+(?P<h>\d{{1,2}})(?:\s*{_AMPM})?"
)
_CLOCK_RE = re.compile(
    r"(?<![\d/.:-])(?P<h>\d{1,2})(?:(?::|h)(?P<m>\d{2})(?::(?P<s>\d{2}))?)?"
    rf"\s*(?:{_AMPM}|(?P<amb>~))?(?![\d/:])"
)
_RELATIVE_DAY_RE = re.compile(
    r"\b(?:(?P<dat>day after (?:tomorrow|tmrw?|tmr))|(?P<tom>tomorrow|tmrw?|tmr|tmw)|(?P<tod>today|tdy))\b"
)
_NEXT_SPAN_RE = re.compile(r"\bnext (?P<u>week|month|year)\b")
_ISO_DATE_RE = re.compile(r"\b(?P<y>\d{4})[-/.](?P<mo>\d{1,2})[-/.](?P<d>\d{1,2})\b")
_NUMERIC_DATE_RE = re.compile(
    r"\b(?P<a>\d{1,2})[/.-](?P<b>\d{1,2})(?:[/.-](?P<y>\d{4}|\d{2}))?\b"
)
_MONTH_FIRST_RE = re.compile(
    rf"\b(?P<mon>{_MONTH_ALT})\.?\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?(?:\s+(?P<y>\d{{4}}))?\b"
)
_DAY_FIRST_RE = re.compile(
    rf"\b(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<mon>{_MONTH_ALT})\.?(?:\s+(?P<y>\d{{4}}))?\b"
)
_ORDINAL_RE = re.compile(r"\b(?P<d>\d{1,2})(?:st|nd|rd|th)\b")
_WEEKDAY_RE = re.compile(
    rf"\b(?:(?P<mod>next|coming)\s+)?(?P<wd>{_WEEKDAY_ALT}|weekend)\b"
)


@dataclass
class _Spec:
    """What the calendar extractors pulled out of the text, before resolution."""

    date_kind: DateKind = "none"
    fixed: date | None = None
    weekday: int | None = None
    next_week: bool = False
    year: int | None = None
    month: int | None = None
    day: int | None = None
    hour: int | None = None
    minute: int = 0
    second: int = 0
    meridiem: Meridiem = "24h"
    hint: Meridiem | None = None
    hint_hour: int | None = None
    day_offset: int = 0
    notes: list[str] = field(default_factory=list)

    def set_date(self, kind: DateKind, **values: object) -> None:
        if self.date_kind != "none":
            raise ParseError("more than one date in the text")
        self.date_kind = kind
        for key, value in values.items():
            setattr(self, key, value)

    def set_time(
        self, hour: int, minute: int = 0, second: int = 0, meridiem: Meridiem = "24h"
    ) -> None:
        if self.hour is not None:
            raise ParseError("more than one time in the text")
        if (
            minute > 59
            or second > 59
            or hour > 23
            or (meridiem in ("am", "pm") and not 1 <= hour <= 12)
        ):
            raise ParseError(f"{hour}:{minute:02d} isn't a valid time")
        self.hour, self.minute, self.second, self.meridiem = (
            hour,
            minute,
            second,
            meridiem,
        )


def _take(
    regex: re.Pattern[str],
    s: str,
    accept: Callable[[re.Match[str]], bool] = lambda m: True,
):
    """Returns the first acceptable match and the text with it blanked out."""
    for m in regex.finditer(s):
        if accept(m):
            return m, f"{s[: m.start()]} {s[m.end() :]}"
    return None, s


def _two_digit_year(y: str | None) -> int | None:
    if y is None:
        return None
    return 2000 + int(y) if len(y) == 2 else int(y)


def _extract(s: str, spec: _Spec, ctx: ParseContext, today: date) -> str:
    """Fills ``spec`` from recognised date and time phrases.

    Returns:
        The text with every recognised phrase blanked out. Anything left
        means part of the input wasn't understood.

    Raises:
        ParseError: two dates or two times, or an invalid one.
    """
    for regex, replacement in _RANGE_SHORTHANDS:
        s = regex.sub(replacement, s)
    s = _AT_HOUR_RE.sub(
        lambda m: (
            f" {m['h']}:{m['m'] or '00'}{'' if len(m['h']) == 2 and m['m'] else '~'} "
        ),
        s,
    )
    s = _OCLOCK_RE.sub(lambda m: f" {m['h']}:00~ ", s)
    s = _FILLER_RE.sub(" ", s)

    m, s = _take(_EOD_RE, s)
    if m:
        spec.set_date("fixed", fixed=today)
        spec.hint_hour = 17
    m, s = _take(_EOW_RE, s)
    if m:
        spec.set_date("weekday", weekday=4)
        spec.hint_hour = 17
    m, s = _take(_TONIGHT_RE, s)
    if m:
        spec.set_date("fixed", fixed=today)
        spec.hint, spec.hint_hour = "pm", 21
    for word, (hint, hour) in _PERIODS.items():
        m, s = _take(re.compile(rf"\b{word}\b"), s)
        if m:
            spec.hint, spec.hint_hour = hint, hour

    m, s = _take(_NOON_RE, s)
    if m:
        spec.set_time(12)
    m, s = _take(_MIDNIGHT_RE, s)
    if m:
        spec.set_time(0)
        spec.day_offset = 1

    m, s = _take(_CLOCK_PHRASE_RE, s)
    if m:
        q = {"half": 30, "quarter": 15}.get(m["q"]) or int(m["q"])
        hour = int(m["h"])
        if m["dir"] in ("past", "after"):
            minute = q
        else:
            hour, minute = (hour - 1) or 12, 60 - q
        ap = m["ap"]
        spec.set_time(
            hour, minute, meridiem="either" if not ap else "am" if ap == "a" else "pm"
        )

    m, s = _take(_CLOCK_RE, s, lambda m: bool(m["m"] or m["ap"] or m["amb"]))
    if m:
        ap = m["ap"]
        meridiem: Meridiem = "am" if ap == "a" else "pm" if ap == "p" else "24h"
        hour = int(m["h"])
        if (
            m["amb"]
            and 1 <= hour <= 12
            or not ap
            and m["m"]
            and 1 <= hour <= 12
            and len(m["h"]) == 1
        ):
            meridiem = "either"
        spec.set_time(hour, int(m["m"] or 0), int(m["s"] or 0), meridiem)

    m, s = _take(_RELATIVE_DAY_RE, s)
    if m:
        offset = 2 if m["dat"] else 1 if m["tom"] else 0
        spec.set_date("fixed", fixed=today + timedelta(days=offset))

    m, s = _take(_NEXT_SPAN_RE, s)
    if m:
        target = {
            "week": today + timedelta(days=7),
            "month": _add_months(today, 1),
            "year": _add_months(today, 12),
        }[m["u"]]
        spec.set_date("fixed", fixed=target)

    m, s = _take(_ISO_DATE_RE, s)
    if m:
        spec.set_date("fixed", fixed=_safe_date(int(m["y"]), int(m["mo"]), int(m["d"])))

    m, s = _take(_NUMERIC_DATE_RE, s)
    if m:
        a, b = int(m["a"]), int(m["b"])
        day, month = (a, b) if ctx.day_first else (b, a)
        if month > 12 >= day:
            day, month = month, day
            spec.notes.append(f"read {m[0]} as day {day}, month {month}")
        year = _two_digit_year(m["y"])
        if year:
            spec.set_date("fixed", fixed=_safe_date(year, month, day))
        else:
            spec.set_date("month_day", month=month, day=day)

    for regex in (_MONTH_FIRST_RE, _DAY_FIRST_RE):
        m, s = _take(regex, s)
        if m:
            month, day = _MONTHS[m["mon"]], int(m["d"])
            if m["y"]:
                spec.set_date("fixed", fixed=_safe_date(int(m["y"]), month, day))
            else:
                spec.set_date("month_day", month=month, day=day)

    m, s = _take(_ORDINAL_RE, s)
    if m:
        spec.set_date("day_of_month", day=int(m["d"]))

    m, s = _take(_WEEKDAY_RE, s)
    if m:
        weekday = 5 if m["wd"] == "weekend" else _WEEKDAYS[m["wd"]]
        spec.set_date("weekday", weekday=weekday, next_week=m["mod"] == "next")

    return s


def _safe_date(y: int, m: int, d: int) -> date:
    try:
        return date(y, m, d)
    except ValueError:
        raise ParseError(f"{y:04d}-{m:02d}-{d:02d} isn't a real date") from None


def _date_candidates(spec: _Spec, today: date) -> Iterator[tuple[date, str | None]]:
    """Yields dates to try in order, each with a note if it's a roll-forward."""
    match spec.date_kind:
        case "fixed":
            yield spec.fixed, None
        case "none":
            yield today, None
            yield today + timedelta(days=1), "rolled to tomorrow"
        case "weekday":
            if spec.next_week:
                monday = today + timedelta(days=7 - today.weekday())
                yield (
                    monday + timedelta(days=spec.weekday),
                    '"next" read as the following week',
                )
            else:
                first = today + timedelta(days=(spec.weekday - today.weekday()) % 7)
                yield first, None
                yield first + timedelta(days=7), "rolled to the following week"
        case "day_of_month":
            if not 1 <= spec.day <= 31:
                raise ParseError(f"there's no day {spec.day} in any month")
            for i in range(13):
                anchor = _add_months(today.replace(day=1), i)
                try:
                    yield (
                        anchor.replace(day=spec.day),
                        None if i == 0 else "rolled to a later month",
                    )
                except ValueError:
                    continue
        case "month_day":
            try:
                date(2000, spec.month, spec.day)
            except ValueError:
                raise ParseError(f"month {spec.month} has no day {spec.day}") from None
            for i in range(9):
                try:
                    yield (
                        date(today.year + i, spec.month, spec.day),
                        None if i == 0 else "rolled to a later year",
                    )
                except ValueError:
                    continue


def _hour_candidates(spec: _Spec) -> tuple[list[int], str | None]:
    """Returns the 24h hours to try (in order) and a note if a guess was made."""
    h = spec.hour
    if h is None:
        h = spec.hint_hour if spec.hint_hour is not None else None
        return ([h] if h is not None else []), None
    if spec.meridiem == "am":
        return [h % 12], None
    if spec.meridiem == "pm":
        return [h % 12 + 12], None
    if spec.meridiem == "24h":
        return [h], None
    if spec.hint:
        hour = h % 12 + (12 if spec.hint == "pm" else 0)
        return [hour], None
    if spec.date_kind != "none":
        hour = h + 12 if 1 <= h <= 6 else h
        return [hour], f"read {h} as {hour:02d}:{spec.minute:02d}"
    return sorted({h % 12, h % 12 + 12}), f"read {h} as whichever of am/pm comes next"


def _parse_calendar(
    s: str, ctx: ParseContext, tz: tzinfo
) -> tuple[datetime, list[str]] | None:
    """Resolves a date/time phrase to the first candidate in the future.

    Returns None if ``s`` isn't entirely a calendar phrase.

    Raises:
        ParseError: every candidate is in the past, or the phrase is invalid.
    """
    now = ctx.current(tz)
    spec = _Spec()
    leftover = _extract(s, spec, ctx, now.date())
    if leftover.strip():
        return None
    if spec.date_kind == "none" and spec.hour is None and spec.hint_hour is None:
        return None

    hours, hour_note = _hour_candidates(spec)
    minute, second = spec.minute, spec.second
    if not hours:
        t = ctx.default_time
        hours, minute, second = [t.hour], t.minute, t.second

    for day, roll_note in _date_candidates(spec, now.date()):
        for hour in hours:
            wall = datetime.combine(day, time(hour, minute, second)) + timedelta(
                days=spec.day_offset
            )
            local, dst_notes = _localize(wall, tz)
            if local > now or not ctx.prefer_future:
                notes = spec.notes + dst_notes
                if roll_note:
                    notes.append(roll_note)
                if hour_note and len(hours) == 1:
                    notes.append(hour_note)
                elif hour_note:
                    notes.append(f"read {spec.hour} as {hour:02d}:{minute:02d}")
                return local, notes
    raise ParseError("that time has already passed")


def parse(text: str, ctx: ParseContext | None = None) -> ParseResult:
    """Parses a human description of a future moment.

    Strategies are tried in order: machine formats (Unix/Discord timestamps,
    ISO 8601), durations ("in 2h30m"), then calendar phrases ("next friday at 5pm").

    Resolution rules worth knowing:

    - A trailing zone ("EST", "UTC+3", "Europe/Berlin") overrides ``ctx.tz``.
      Abbreviations map to a region, so "EST" in July means New York summer
      time; ambiguous ones (AST, GST) aren't recognised.
    - Durations of a day or more move the wall clock in the target zone, so
      "in 1 day" keeps the same local time across a DST change. Shorter units
      are elapsed time. A bare trailing number takes the next unit down
      ("1h30" is 90 minutes).
    - An hour without am/pm ("at 5", "5:30") resolves to whichever comes next
      when no date is given; with a date, 1-6 means pm and 7-12 means am/noon.
      Zero-padded or 13+ hours ("05:30", "17:30") are taken as 24h.
    - "midnight" is the end of the named day: "friday midnight" is 00:00 Saturday.
    - Wall times inside a DST gap move forward past it; repeated times use
      the first occurrence. Both cases add a note.

    Args:
        text: user input.
        ctx: resolution settings; defaults to UTC, now.

    Returns:
        The parsed instant plus the assumptions behind it.

    Raises:
        ParseError: the text isn't understood, is in the past, is too far
            ahead, or contradicts itself (two dates, an invalid day).
    """
    ctx = ctx or ParseContext()
    now = ctx.current()

    if machine := _parse_machine(text, ctx):
        when, kind = machine
        local, notes = when.astimezone(ctx.tz), []
    else:
        s, tz = _split_timezone(_normalize(text))
        tz = tz or ctx.tz
        if not s:
            raise ParseError("no time given")
        kind = "duration"
        found = _parse_duration(s, ctx, tz)
        if found is None:
            kind = "calendar"
            found = _parse_calendar(s, ctx, tz)
        if found is None:
            raise ParseError(f"couldn't understand {text!r}")
        local, notes = found

    if local <= now:
        raise ParseError("that time has already passed")
    if local - now > ctx.max_ahead:
        raise ParseError(f"that's more than {ctx.max_ahead.days} days away")
    return ParseResult(
        when=local.astimezone(UTC), local=local, kind=kind, notes=tuple(notes)
    )


def parse_when(text: str, ctx: ParseContext | None = None) -> datetime | None:
    """Drop-in replacement for the old parser: UTC datetime, or None on any failure."""
    try:
        return parse(text, ctx).when
    except ParseError:
        return None
