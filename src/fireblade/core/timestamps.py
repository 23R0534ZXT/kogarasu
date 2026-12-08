"""Forensic clock formatting. Source precision and timezone text are never rewritten."""

import calendar
import re
import sys
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytz

_HOUR = r"(?:[01][0-9]|2[0-3])"
_MINUTE = r"[0-5][0-9]"
_OFFSET = rf"[+-]{_HOUR}(?::?{_MINUTE}(?::?{_MINUTE})?)?"
_ISO = re.compile(
    rf"^([0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})[ T]({_HOUR}:{_MINUTE}:{_MINUTE})"
    rf"(?:[.,]([0-9]+))?((?:Z|{_OFFSET})?)$"
)
_WALL = re.compile(
    rf"[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}[ T]{_HOUR}:{_MINUTE}"
    rf"(?::{_MINUTE}(?:[.,][0-9]+)?)?(?:Z| UTC|{_OFFSET})?"
)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def case_zone(name):
    if not isinstance(name, str) or name not in pytz.all_timezones_set:
        raise ValueError("Choose a valid IANA time zone, such as Europe/Paris.")
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        # Windows may have no system tzdb. pytz ships IANA TZif files with the app.
        with pytz.open_resource(name) as source:
            return ZoneInfo.from_file(source, key=name)


def _clock_value(value, source_zone, display_zone, separator, *, preserve_format=False):
    if value is None or value == "":
        return ""
    text = value.isoformat() if hasattr(value, "isoformat") else str(value)
    if not _WALL.fullmatch(text.strip()):
        return text  # Calendar-only deadlines and source text keep their meaning.
    try:
        instant = datetime.fromisoformat(
            text.strip().replace(" UTC", "+00:00").replace("Z", "+00:00")
        )
        if instant.tzinfo is None:
            zone = case_zone(source_zone)
            wall = instant.replace(tzinfo=zone)
            other = wall.replace(fold=1)
            # ICU/DuckDB chooses the later instant at a repeated or missing local hour.
            instant = min((wall, other), key=lambda dt: dt.utcoffset())
        local = instant.astimezone(case_zone(display_zone))
    except (ValueError, OverflowError):
        return text
    fraction = re.search(r"[.,](\d+)", text)
    digits = fraction.group(1) if fraction else ""
    if preserve_format:
        separator = text[10]
    else:
        digits = digits.rstrip("0")
    local_iso = local.replace(microsecond=0).isoformat(sep=separator)
    suffix = "Z" if display_zone == "UTC" else local_iso[19:]
    return local_iso[:19] + ("." + digits if digits else "") + suffix


def canonical_time(value, assumed_zone="UTC"):
    """Read an instant as UTC, retaining fractional digits beyond Python's microseconds."""
    return _clock_value(value, assumed_zone, "UTC", "T")


def case_time(value, zone="UTC", *, preserve_format=False):
    """Display an instant in the case zone, optionally keeping its separator and fractional width."""
    return _clock_value(value, "UTC", zone, " ", preserve_format=preserve_format)


def stat_time(info, field):
    """UTC ISO timestamp with the precision recorded by the host or image reader."""
    if (
        field == "st_birthtime"
        and sys.platform == "win32"
        and not hasattr(info, "st_birthtime")
        and not hasattr(info, "st_birthtime_ns")
    ):
        # Python before 3.12 exposes Windows creation time as st_ctime.
        field = "st_ctime"
    ns = getattr(info, field + "_ns", None)
    if ns is None:
        value = getattr(info, field, None)
        return datetime.fromtimestamp(value, UTC).isoformat() if value is not None else None
    return time_from_ns(ns)


def time_from_ns(ns):
    """Format signed Unix nanoseconds as UTC without losing precision."""
    seconds, fraction = divmod(ns, 1_000_000_000)
    instant = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds)
    if fraction % 1000:
        return instant.replace(tzinfo=None).isoformat() + f".{fraction:09d}+00:00"
    return instant.replace(microsecond=fraction // 1000).isoformat()


def range_bound(value, zone, *, end=False):
    """Inclusive UTC nanoseconds for a case-local ISO instant or a whole calendar day."""
    if len(value) > 64:
        raise ValueError("Invalid ISO date.")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        day = date.fromisoformat(value)
        # A calendar day includes both occurrences of a repeated midnight.
        # fold=0 also advances a missing midnight across the forward transition.
        if end and day == date.max:
            last = datetime.combine(day, datetime.max.time(), case_zone(zone))
            delta = last - _EPOCH
            return (delta.days * 86400 + delta.seconds) * 10**9 + delta.microseconds * 1000 + 999
        midnight = datetime.combine(
            day + timedelta(days=int(end)), datetime.min.time(), case_zone(zone)
        )
        delta = midnight - _EPOCH
        return (delta.days * 86400 + delta.seconds) * 10**9 - int(end)
    if not _WALL.fullmatch(value.strip()):
        raise ValueError("Invalid ISO date.")
    stamp = canonical_time(value, zone)
    if not stamp.endswith("Z"):
        raise ValueError("Invalid ISO date.")
    dt = datetime.fromisoformat(stamp)
    delta = dt.replace(microsecond=0) - datetime(1970, 1, 1, tzinfo=UTC)
    digits = re.search(r"\.(\d+)", stamp)
    if digits and digits[1][9:].strip("0"):
        raise ValueError("Timestamp exceeds nanosecond precision.")
    ns = int(digits[1].ljust(9, "0")[:9]) if digits else 0
    return (delta.days * 86400 + delta.seconds) * 10**9 + ns


def display_timestamp(value, mode="source"):
    if mode == "source":
        return value
    match = _ISO.fullmatch(value.strip())
    if not match:
        return value
    try:
        datetime.fromisoformat(value.strip())
    except ValueError:
        return value
    date, clock, fraction, zone = match.groups()
    if mode == "iso7":
        # Never remove precision greater than seven source digits.
        fraction = (fraction or "").ljust(7, "0")
    return date + " " + clock + ("." + fraction if fraction else "") + zone


def calendar_text_sql(column):
    """DuckDB also accepts words and normalizes impossible offsets. Require a calendar reading."""
    year = r"(?:[1-9][0-9]{3}|0[1-9][0-9]{2}|00[1-9][0-9]|000[1-9])"
    day = rf"{year}[-/][0-9]{{1,2}}[-/][0-9]{{1,2}}"
    clock = rf"{_HOUR}:{_MINUTE}(?::{_MINUTE}(?:[.,][0-9]{{1,9}}0*)?)?"
    zone = rf"(?:[ ]*(?:[Zz]|{_OFFSET})|[ ]+[A-Za-z][A-Za-z0-9_+/-]*)?"
    pattern = rf"^{day}(?:[ T]{clock}{zone})?$"
    text = f"replace(regexp_extract(trim(cast({column} AS VARCHAR)), '{pattern}'), ',', '.')"
    return f"regexp_replace({text}, '([0-9])z$', '\\1Z')"


def timestamp_key(column, instant=None):
    """UTC nanosecond order key, including dates outside TIMESTAMP_NS's range."""
    instant = instant or f"try_cast({calendar_text_sql(column)} AS TIMESTAMPTZ)"
    return (
        f"cast(epoch_us({instant}) AS HUGEINT)*1000 + "
        f"try_cast(right(rpad(regexp_extract({column}, '[.,]([0-9]+)',1),9,'0'),3) AS HUGEINT)"
    )


_PATTERN = re.compile(
    r"'[^']*'|\"[^\"]*\"|\\.|yyyy|yyy|yy|y|MMMM|MMM|MM|M|dddd|ddd|dd|d|HH|H|hh|h|mm|m|ss|s|f{1,9}|F{1,9}|zzz|zz|z|K|tt|t|[^A-Za-z\\'\"]+"
)


@lru_cache(maxsize=64)
def date_pattern(pattern):
    if not isinstance(pattern, str) or not 1 <= len(pattern) <= 256:
        raise ValueError("Format de date limité à 256 caractères")
    pattern = {
        "o": "yyyy-MM-dd'T'HH:mm:ss.fffffffK",
        "O": "yyyy-MM-dd'T'HH:mm:ss.fffffffK",
        "s": "yyyy-MM-dd'T'HH:mm:ss",
    }.get(pattern, pattern)
    tokens = []
    at = 0
    while at < len(pattern):
        match = _PATTERN.match(pattern, at)
        if not match:
            raise ValueError(f"Jeton de format de date non traduit au caractère {at + 1}")
        tokens.append(match.group())
        at = match.end()
    return tuple(tokens)


def format_timestamp(value, pattern):
    match = _ISO.fullmatch(value.strip())
    if not match:
        return value
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return value
    _date, _clock, fraction, zone = match.groups()
    fraction = fraction or ""
    offset = zone if zone and zone != "Z" else "+00:00"
    if len(offset) == 3:
        offset += ":00"
    if len(offset) == 5:
        offset = offset[:3] + ":" + offset[3:]
    fields = {
        "yyyy": f"{dt.year:04}",
        "yyy": f"{dt.year:03}",
        "yy": f"{dt.year % 100:02}",
        "y": str(dt.year % 100),
        "MMMM": calendar.month_name[dt.month],
        "MMM": calendar.month_abbr[dt.month],
        "MM": f"{dt.month:02}",
        "M": str(dt.month),
        "dddd": calendar.day_name[dt.weekday()],
        "ddd": calendar.day_abbr[dt.weekday()],
        "dd": f"{dt.day:02}",
        "d": str(dt.day),
        "HH": f"{dt.hour:02}",
        "H": str(dt.hour),
        "hh": f"{dt.hour % 12 or 12:02}",
        "h": str(dt.hour % 12 or 12),
        "mm": f"{dt.minute:02}",
        "m": str(dt.minute),
        "ss": f"{dt.second:02}",
        "s": str(dt.second),
        "zzz": offset if zone else "",
        "zz": offset[:3] if zone else "",
        "z": offset[0] + str(int(offset[1:3])) if zone else "",
        "K": zone,
        "tt": "AM" if dt.hour < 12 else "PM",
        "t": "A" if dt.hour < 12 else "P",
    }
    result = []
    for token in date_pattern(pattern):
        if token in fields:
            result.append(fields[token] or "")
        elif token[0] in ("f", "F"):
            # The seven-digit forensic display must not hide finer source data.
            size = max(len(token), len(fraction)) if len(token) >= 7 else len(token)
            text = fraction.ljust(size, "0")[:size]
            result.append(text.rstrip("0") if token[0] == "F" else text)
        elif token[0] in ("'", '"'):
            result.append(token[1:-1])
        elif token[0] == "\\":
            result.append(token[1:])
        else:
            result.append(token)
    return "".join(result)
