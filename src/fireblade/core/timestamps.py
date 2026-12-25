"""Forensic clock formatting. Source precision and timezone text are never rewritten."""

import calendar
import re
import sys
from datetime import UTC, date, datetime, timedelta, timezone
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
_IANA = r"[A-Za-z][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+)+"
_NUMERIC_ZONE = r"([+-])([0-9]{1,2})(?::?([0-9]{2})(?::?([0-9]{2}))?)?"
_FRACTION = r":[0-9]{2}:[0-9]{2}[.,]([0-9]+)"

_MONTHS = (
    "jan january janvier janv",
    "feb february fév févr février fev fevr fevrier",
    "mar march mars",
    "apr april avr avril",
    "may mai",
    "jun june juin",
    "jul july juil juillet",
    "aug august août aout",
    "sep sept september septembre",
    "oct october octobre",
    "nov november novembre",
    "dec december déc décembre decembre",
)
_MONTH_SQL = (
    "MAP {"
    + ", ".join(
        f"'{name}':'{number:02d}'"
        for number, names in enumerate(_MONTHS, 1)
        for name in names.split()
    )
    + "}"
)
_WORD = r"[A-Za-zÀ-ÿ]+\.?"
_YEAR_FIRST = r"([0-9]{4})[-/.]([0-9]{1,2})[-/.]([0-9]{1,2})"
_YEAR_LAST = r"([0-9]{1,2})[/.-]([0-9]{1,2})[/.-]([0-9]{4})"
_MONTH_FIRST = rf"({_WORD}) +([0-9]{{1,2}}),? +([0-9]{{4}})"
_DAY_FIRST = rf"([0-9]{{1,2}}) +({_WORD}) +([0-9]{{4}})"
_DATE_FORMS = "|".join(
    pattern.replace("(", "(?:") for pattern in (_YEAR_FIRST, _YEAR_LAST, _MONTH_FIRST, _DAY_FIRST)
)
_DATE_SEPARATOR = r"(?:, +| +(?:at|à) +|[ T]+)"
_MERIDIEM = r"[AP]\.?M\.?"
_CLOCK_REST = rf":{_MINUTE}(?::{_MINUTE}(?:[.,][0-9]+)?)?"
_CLOCK_HOUR = r"(?:0?[1-9]|1[0-2])"
_CLOCK_24H = rf"(?:[01]?[0-9]|2[0-3]){_CLOCK_REST}"
_CLOCK_SPACE = r"[ \x{00a0}\x{202f}]"
_CLOCK_ZONE = rf"(?:Z|[A-Z]{{2,5}}|{_IANA}|(?:UTC|GMT)? *[+-][0-9:]+)(?: +\([A-Za-z][A-Za-z ]*\))?"
_MERIDIEM_VALUE = (
    rf"(?i)^((?:(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),? +)?"
    rf"(?:{_DATE_FORMS}){_DATE_SEPARATOR})?)"
    rf"({_CLOCK_HOUR})({_CLOCK_REST}){_CLOCK_SPACE}*({_MERIDIEM})"
    rf"({_CLOCK_SPACE}*{_CLOCK_ZONE})?$"
)
_MERIDIEM_DISPLAY = re.compile(_MERIDIEM_VALUE.replace(_CLOCK_SPACE, "[ \u00a0\u202f]"))
_CALENDAR = (
    rf"(?i)^({_DATE_FORMS})"
    rf"(?:{_DATE_SEPARATOR}([0-9]{{1,2}}):([0-5][0-9])"
    rf"(?::([0-5][0-9])(?:[.,]([0-9]{{1,9}}0*))?)? *({_MERIDIEM})?"
    r" *([^ ]+(?: +[^ ]+)?)?)?$"
)
_CTIME_ORDER = (
    rf"(?i)^({_WORD} +[0-9]{{1,2}}) +({_HOUR}:{_MINUTE}:{_MINUTE}"
    rf"(?:[.,][0-9]{{1,9}}0*)?) +([0-9]{{4}})( +.+)?$"
)
_ISO_FAST = (
    rf"[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}(?:[ T]{_HOUR}:{_MINUTE}:{_MINUTE}"
    rf"(?:[.,][0-9]{{1,9}}0*)?(?:Z|[+-]{_HOUR}:{_MINUTE}(?::{_MINUTE})?)?)?"
)


def meridiem_display(value):
    """Return a 24-hour grid label for a source clock with an AM/PM marker."""
    if not isinstance(value, str) or len(value) > 256 or ":" not in value:
        return None
    match = _MERIDIEM_DISPLAY.fullmatch(value.strip())
    if not match:
        return None
    prefix, hour, rest, marker, zone = match.groups()
    clock = f"{int(hour) % 12 + (12 if marker[0].upper() == 'P' else 0):02d}{rest}"
    return prefix + clock + (" " + zone.strip() if zone else "")


def has_meridiem_sql(column):
    return f"length({column}) <= 256 AND regexp_full_match(trim({column}), '{_MERIDIEM_VALUE}')"


def sql_let(value, name, body):
    """Evaluate a row-local SQL value once, also when it is a bound parameter."""
    return f"list_extract(list_transform([{value}], lambda {name}: ({body})), 1)"


def fixed_offset_seconds(name):
    if not isinstance(name, str):
        return None
    match = re.fullmatch(rf"(?i)(?:UTC|GMT)? *{_NUMERIC_ZONE}", name)
    if not match:
        return None
    sign, hours, minutes, seconds = match.groups()
    hours, minutes, seconds = int(hours), int(minutes or 0), int(seconds or 0)
    if hours > 23 or minutes > 59 or seconds > 59:
        return None
    return (-1 if sign == "-" else 1) * (3600 * hours + 60 * minutes + seconds)


def source_timezone(name):
    """Validate IANA zones and explicit fixed offsets for source wall clocks."""
    if not isinstance(name, str) or not name:
        raise ValueError("Choose an IANA source time zone or a fixed UTC offset.")
    if name.upper() in ("UTC", "GMT", "Z"):
        return "UTC"
    offset = fixed_offset_seconds(name)
    if offset is not None:
        hours, remainder = divmod(abs(offset), 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"UTC{'-' if offset < 0 else '+'}{hours:02d}:{minutes:02d}" + (
            f":{seconds:02d}" if seconds else ""
        )
    case_zone(name)
    return name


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
    stripped = text.strip()
    if not _WALL.fullmatch(stripped):
        return text  # Calendar-only deadlines and source text keep their meaning.
    try:
        instant = datetime.fromisoformat(
            stripped.replace(" UTC", "+00:00").replace("Z", "+00:00")
        )
        if instant.tzinfo is None:
            fixed = fixed_offset_seconds(source_zone)
            zone = case_zone(source_zone) if fixed is None else timezone(timedelta(seconds=fixed))
            wall = instant.replace(tzinfo=zone)
            other = wall.replace(fold=1)
            # ICU/DuckDB chooses the later instant at a repeated or missing local hour.
            instant = min((wall, other), key=lambda dt: dt.utcoffset())
        local = instant.astimezone(case_zone(display_zone))
    except (ValueError, OverflowError):
        return text
    fraction = re.search(r"[.,](\d+)", stripped)
    digits = fraction.group(1) if fraction else ""
    if preserve_format:
        separator = stripped[10]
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


def _calendar_day_sql(value, date_order):
    def parts(pattern, names, body):
        return sql_let(f"regexp_extract({value}, '^{pattern}$', {names})", "fb_day", body)

    first, second = "try_cast(fb_day.a AS INTEGER)", "try_cast(fb_day.b AS INTEGER)"

    def ordered(month, day):
        return f"nullif(nullif(fb_day.y,''),'0000') || '-' || lpad({month}, 2, '0') || '-' || lpad({day}, 2, '0')"

    lookup = f"map_extract_value({_MONTH_SQL}, lower(rtrim(fb_day.m, '.')))"
    month_first = ordered("fb_day.a", "fb_day.b")
    day_first = ordered("fb_day.b", "fb_day.a")
    numeric = {
        "auto": f"CASE WHEN {first}>12 THEN {day_first} WHEN {second}>12 OR {first}={second} THEN {month_first} END",
        "dmy": day_first,
        "mdy": month_first,
    }[date_order]
    return (
        "coalesce("
        + ", ".join(
            (
                parts(_YEAR_FIRST, "['y','m','d']", ordered("fb_day.m", "fb_day.d")),
                parts(_MONTH_FIRST, "['m','d','y']", ordered(lookup, "fb_day.d")),
                parts(_DAY_FIRST, "['d','m','y']", ordered(lookup, "fb_day.d")),
                parts(_YEAR_LAST, "['a','b','y']", numeric),
            )
        )
        + ")"
    )


def _calendar_zone_sql(value):
    # Normalize abbreviations only when they identify a fixed offset. IANA names
    # retain their date-dependent rules. Abbreviations such as CST are ambiguous.
    fixed = sql_let(
        f"regexp_extract({value}, '(?i)^(?:UTC|GMT)? *{_NUMERIC_ZONE}$', ['sign','h','m','s'])",
        "fb_offset",
        "CASE WHEN try_cast(fb_offset.h AS INTEGER) <= 23 "
        "AND coalesce(try_cast(fb_offset.m AS INTEGER), 0) <= 59 "
        "AND coalesce(try_cast(fb_offset.s AS INTEGER), 0) <= 59 THEN "
        "fb_offset.sign || lpad(fb_offset.h, 2, '0') || ':' || lpad(fb_offset.m, 2, '0') "
        "|| CASE WHEN fb_offset.s <> '' THEN ':' || fb_offset.s ELSE '' END END",
    )
    return (
        f"CASE WHEN {value}='' THEN '' WHEN upper({value}) IN ('Z','UTC','GMT') THEN 'Z' "
        f"WHEN upper({value})='CET' THEN '+01:00' WHEN upper({value})='CEST' THEN '+02:00' "
        f"WHEN regexp_full_match({value}, '{_IANA}') THEN ' ' || {value} ELSE {fixed} END"
    )


def calendar_text_sql(column, date_order="auto"):
    """Normalize evidence dates to ISO while leaving source cells untouched."""
    text = "replace(replace(fb_text, chr(160), ' '), chr(8239), ' ')"
    # Browser exports sometimes append a human-readable name after a numeric zone.
    text = rf"regexp_replace({text}, '([+-][0-9]{{1,2}}(?::?[0-9]{{2}})?) +\([A-Za-z][A-Za-z ]*\)$', '\1')"
    # CSVs and RFC-style exports may carry a weekday before the calendar date.
    text = f"regexp_replace({text}, '(?i)^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),? +', '')"
    # Apache/ctime records put the year after the clock. Reorder only the
    # parsing expression; the source cell and its fractional digits stay intact.
    text = rf"regexp_replace({text}, '{_CTIME_ORDER}', '\1 \3 \2\4')"
    day = _calendar_day_sql("fb_calendar.day", date_order)
    time_zone = _calendar_zone_sql(r"trim(regexp_replace(fb_calendar.zone, '^\((.*)\)$', '\1'))")
    hour = "try_cast(fb_calendar.hour AS INTEGER)"
    hours = (
        f"CASE WHEN fb_calendar.meridiem='' AND {hour} <= 23 THEN {hour} "
        f"WHEN fb_calendar.meridiem<>'' AND {hour} BETWEEN 1 AND 12 THEN "
        f"({hour} % 12) + CASE WHEN upper(left(fb_calendar.meridiem,1))='P' THEN 12 ELSE 0 END END"
    )
    parsed = sql_let(
        f"regexp_extract({text}, '{_CALENDAR}', ['day','hour','minute','second','fraction','meridiem','zone'])",
        "fb_calendar",
        f"CASE WHEN fb_calendar.hour='' THEN {day} ELSE {day} || 'T' || "
        f"lpad(cast(({hours}) AS VARCHAR),2,'0') || ':' || fb_calendar.minute || ':' "
        f"|| coalesce(nullif(fb_calendar.second,''),'00') || "
        f"CASE WHEN fb_calendar.fraction<>'' THEN '.' || fb_calendar.fraction ELSE '' END || {time_zone} END",
    )
    # Most structured exports already carry ISO values. Keep their sort/filter
    # path cheap and reserve the format parser for other readings.
    return sql_let(
        f"trim(cast({column} AS VARCHAR))",
        "fb_text",
        f"CASE WHEN regexp_full_match(fb_text, '{_ISO_FAST}') AND left(fb_text,4)<>'0000' "
        f"THEN replace(fb_text, ',', '.') WHEN length(fb_text)<=256 THEN {parsed} END",
    )


def timestamp_key(column, instant=None):
    """UTC nanosecond order key, including dates outside TIMESTAMP_NS's range."""
    instant = instant or f"try_cast({calendar_text_sql(column)} AS TIMESTAMPTZ)"
    return (
        f"cast(epoch_us({instant}) AS HUGEINT)*1000 + "
        f"try_cast(right(rpad(regexp_extract({column}, '{_FRACTION}',1),9,'0'),3) AS HUGEINT)"
    )


def timestamp_order_key(column):
    """Sort calendar instants exactly, and support standalone AM/PM clocks."""
    reading = f"regexp_extract(trim({column}), '{_MERIDIEM_VALUE}', ['day','hour','rest','marker','zone'])"
    hour = "try_cast(fb_time.hour AS INTEGER) % 12"
    standalone = sql_let(
        reading,
        "fb_time",
        "CASE WHEN fb_time.day='' THEN "
        "epoch_ns(try_cast(lpad(cast("
        f"({hour} + CASE WHEN upper(left(fb_time.marker,1))='P' THEN 12 ELSE 0 END)"
        " AS VARCHAR),2,'0') || replace(fb_time.rest,',','.') AS TIME_NS)) "
        f"ELSE NULL END",
    )
    plain = (
        f"CASE WHEN regexp_full_match(trim({column}), '{_CLOCK_24H}') "
        f"THEN epoch_ns(try_cast(replace({column},',','.') AS TIME_NS)) END"
    )
    return f"coalesce({timestamp_key(column)}, {standalone}, {plain})"


def calendar_clock_sql(column, assumed_zone, declared_zone=None, date_order="auto"):
    """Resolve one calendar value, retaining how its zone was established."""
    zone = source_timezone(declared_zone or assumed_zone)
    fallback = sql_quote(zone)
    named = f"nullif(regexp_extract(fb_iso, ' ({_IANA})$', 1), '')"
    offset = f"nullif(regexp_extract(fb_iso, '(Z|{_OFFSET})$', 1), '')"
    # A date ending in -DD has no offset. Normalized numeric zone text always
    # includes a colon, so a calendar day cannot look like the hour of an offset.
    offset = f"CASE WHEN length(fb_iso)>10 AND fb_zone IS NULL THEN {offset} END"
    wall = f"try_cast(regexp_replace(fb_iso, '(?:Z|{_OFFSET}| {_IANA})$', '') AS TIMESTAMP)"
    wall = f"CASE WHEN length(fb_iso)=10 THEN try_cast(fb_iso AS TIMESTAMP) ELSE {wall} END"
    explicit = "(fb_offset IS NOT NULL OR fb_zone IS NOT NULL)"
    local_zone = f"coalesce(fb_zone, {fallback})"
    recorded_zone = f"coalesce(nullif(fb_offset, 'Z'), fb_zone, CASE WHEN fb_offset='Z' THEN 'UTC' ELSE {local_zone} END)"
    # A chosen fixed offset uses arithmetic. A named zone must resolve through
    # the date-specific rules, even if the case is displayed in a different zone.
    fixed = fixed_offset_seconds(zone)
    local = "TRY(timezone(fb_local_zone, fb_wall))"
    if fixed is not None:
        local = f"CASE WHEN fb_local_zone={fallback} THEN timezone('UTC',fb_wall) - ({fixed})*INTERVAL 1 SECOND ELSE {local} END"
    instant = (
        f"CASE WHEN fb_offset IS NOT NULL THEN try_cast(fb_iso AS TIMESTAMPTZ) ELSE {local} END"
    )
    # DuckDB chooses an instant for a repeated or missing wall time. Check the
    # round trip and the offset on the previous day before treating it as exact.
    transition_zone = "fb_offset IS NULL AND fb_local_zone<>'UTC'" + (
        f" AND fb_local_zone<>{fallback}" if fixed is not None else ""
    )
    other = "TRY(timezone(fb_local_zone, fb_wall - INTERVAL 24 HOUR)) + INTERVAL 24 HOUR"
    conflict = ""
    if declared_zone:
        wall_at_declared_zone = (
            f"timezone('UTC',fb_instant) + ({fixed})*INTERVAL 1 SECOND"
            if fixed is not None
            else f"timezone({fallback}, fb_instant)"
        )
        conflict = f"WHEN {explicit} AND ({wall_at_declared_zone}) <> fb_wall THEN 'conflict' "
    zone_status = (
        "declared_utc"
        if declared_zone == "UTC"
        else "declared_zone"
        if declared_zone
        else "assumed"
    )
    status = (
        "CASE WHEN fb_iso IS NULL OR fb_wall IS NULL OR NOT isfinite(fb_wall) THEN 'invalid' "
        "WHEN fb_instant IS NULL OR NOT isfinite(fb_instant) THEN 'invalid' "
        f"WHEN {transition_zone} AND timezone(fb_local_zone, fb_instant) <> fb_wall THEN 'gap' "
        + conflict
        + f"WHEN {transition_zone} AND (CASE WHEN ({other}) <> fb_instant "
        f"THEN timezone(fb_local_zone, ({other})) = fb_wall ELSE false END) THEN 'repeated' "
        "WHEN length(fb_iso)=10 THEN 'date_only' "
        f"WHEN {explicit} THEN 'explicit' ELSE '{zone_status}' END"
    )
    result = (
        "struct_pack(ns := CASE WHEN fb_status NOT IN ('invalid','gap','conflict') THEN "
        f"{timestamp_key(column, 'fb_instant')} END, status := fb_status, zone := {recorded_zone}, "
        f"assumed := NOT {explicit} AND {str(declared_zone is None).lower()}, "
        "offset_seconds := CASE WHEN fb_status NOT IN ('invalid','gap','conflict') THEN "
        "((epoch_us(timezone('UTC',fb_wall)) - epoch_us(fb_instant)) // 1000000)::INTEGER END)"
    )
    for name, value in reversed(
        (
            ("fb_iso", calendar_text_sql(column, date_order)),
            ("fb_zone", named),
            ("fb_offset", offset),
            ("fb_wall", wall),
            ("fb_local_zone", local_zone),
            ("fb_instant", instant),
            ("fb_status", status),
        )
    ):
        result = sql_let(value, name, result)
    return result


def sql_quote(value):
    return "'" + value.replace("'", "''") + "'"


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
