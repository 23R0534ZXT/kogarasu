"""Small, editable display presets. They never transform source evidence."""

import re
from dataclasses import dataclass

from fireblade.core.models import Filter, FilterGroup, FormatRule, View


def field_key(name):
    """Compare declared profile fields with real headers.

    Parser exports and the catalogue disagree on punctuation: 'Visit Time' in
    the CSV, 'VisitTime' in the profile. Case alone is not enough.
    """
    return re.sub(r"[^a-z0-9]", "", str(name).casefold())


@dataclass(frozen=True)
class Profile:
    name: str
    signature: tuple[str, ...]
    timestamp: tuple[str, ...]
    columns: tuple[str, ...]
    booleans: tuple[str, ...] = ()
    transforms: tuple = ()


PROFILES = (
    Profile(
        "MFTECmd",
        ("EntryNumber", "ParentPath", "FileName"),
        ("Created0x10", "Created0x30"),
        (
            "EntryNumber",
            "ParentPath",
            "FileName",
            "Extension",
            "InUse",
            "Created0x10",
            "LastModified0x10",
            "LastRecordChange0x10",
            "LastAccess0x10",
        ),
    ),
    Profile(
        "EvtxECmd",
        ("EventId", "Provider", "Channel"),
        ("TimeCreated",),
        (
            "TimeCreated",
            "EventId",
            "Level",
            "Provider",
            "Channel",
            "Computer",
            "UserName",
            "MapDescription",
            "PayloadData1",
            "ExecutableInfo",
        ),
    ),
    Profile(
        "PECmd",
        ("ExecutableName", "RunCount", "LastRun"),
        ("LastRun",),
        (
            "ExecutableName",
            "SourceFilename",
            "RunCount",
            "LastRun",
            "PreviousRun0",
            "Volume0Name",
        ),
    ),
    Profile(
        "Hayabusa",
        ("Timestamp", "Computer", "Level", "RuleTitle"),
        ("Timestamp",),
        (
            "Timestamp",
            "Computer",
            "Level",
            "EventID",
            "RuleTitle",
            "Details",
            "RecordID",
        ),
    ),
    Profile(
        "Plaso L2T CSV",
        ("date", "time", "timezone", "MACB", "sourcetype"),
        (),
        (
            "date",
            "time",
            "timezone",
            "MACB",
            "source",
            "sourcetype",
            "user",
            "host",
            "short",
            "desc",
        ),
    ),
)


def all_profiles():
    from fireblade.core.profile_catalog import CATALOG
    from fireblade.core.profile_plugins import load_plugins

    custom, _errors = load_plugins()

    def tokens(values):
        """Some declarations were recorded as one tab-joined line; split them."""
        result = []
        for value in values:
            result.extend(part for part in str(value).split("\t") if part)
        return tuple(result)

    def profile(data):
        return Profile(
            data["name"],
            tokens(data["signature"]),
            tokens(data.get("timestamp", [])),
            tokens(data.get("columns", [])),
            tokens(data.get("booleans", [])),
            tuple(data.get("transforms", [])),
        )

    return tuple(profile(p) for p in custom) + tuple(profile(p) for p in CATALOG) + PROFILES


def detect_profile(headers):
    present = {h.casefold() for h in headers}
    best = None
    for profile in all_profiles():
        if not profile.signature:
            continue
        if not all(h.casefold() in present for h in profile.signature):
            continue
        # The most specific match wins. A subset test alone let a narrow profile
        # swallow a detailed export: Hayabusa verbose columns were read as the
        # standard profile, Chainsaw persistence as indicator removal, and so on.
        if best is None or len(profile.signature) > len(best.signature):
            best = profile
    return best


def profile_view(profile, headers):
    lookup = {h.casefold(): i for i, h in enumerate(headers)}
    # Tolerant index for declared timestamps only: the display order and the
    # boolean mapping stay strictly name-based.
    tolerant = {}
    for index, header in enumerate(headers):
        tolerant.setdefault(field_key(header), index)
    timestamp = next(
        (lookup[h.casefold()] for h in profile.timestamp if h.casefold() in lookup),
        None,
    )
    if timestamp is None:
        timestamp = next(
            (tolerant[field_key(h)] for h in profile.timestamp if field_key(h) in tolerant),
            None,
        )
    view = View(
        sort_column=timestamp,
        sort_type="timestamp" if timestamp is not None else "text",
    )
    view.timestamp_columns = [
        lookup[h.casefold()] for h in profile.timestamp if h.casefold() in lookup
    ]
    if not view.timestamp_columns:
        view.timestamp_columns = [
            tolerant[field_key(h)] for h in profile.timestamp if field_key(h) in tolerant
        ]
    view.boolean_columns = [
        lookup[h.casefold()] for h in profile.booleans if h.casefold() in lookup
    ]
    if profile.name.startswith("Hayabusa") and "level" in lookup:
        for value, background in [
            ("crit", "#ffc7ce"),
            ("high", "#ffdfad"),
            ("med", "#fff4c2"),
        ]:
            view.format_rules.append(
                FormatRule(
                    FilterGroup("and", [Filter(lookup["level"], "eq", value)]),
                    background,
                )
            )
    descriptions = [
        lookup[h]
        for h in (
            "desc",
            "source_long",
            "sourcelong",
            "artifactname",
            "description",
            "sourcetype",
        )
        if h in lookup
    ]
    if profile.name in (
        "ForensicTimeline",
        "PsortTimeline",
        "L2tTimeline",
        "MactimeTimeline",
        "Plaso L2T CSV",
        "KapeTriage",
    ):
        for tokens, color in [
            (("prefetch", "execution", "amcache", "registry"), "#e2efda"),
            (("lnk", "jump", "shellbag", "folder"), "#ddebf7"),
            (("deleted", "recycle", "deletion"), "#fce4d6"),
            (("http", "url", "web", "visited"), "#fff2cc"),
            (("event log", "evtx", "winevt"), "#e4dfec"),
        ]:
            conditions = [
                Filter(column, "contains", token) for column in descriptions for token in tokens
            ]
            if conditions:
                view.format_rules.append(FormatRule(FilterGroup("or", conditions), color))
    planned = profile_transformations(
        profile, [h for h in headers if not h.startswith("Fireblade_")]
    )
    normalized = [
        lookup[d["name"].casefold()]
        for d in planned
        if d["operation"] == "timestamp" and d["name"].casefold() in lookup
    ]
    normalized += [
        i
        for i, h in enumerate(headers)
        if (
            h.startswith("Fireblade_UTC_")
            or h.casefold() in {name.casefold() for name in profile.timestamp}
            or field_key(h) in {field_key(name) for name in profile.timestamp}
        )
        and i not in normalized
    ]
    view.timestamp_columns = list(dict.fromkeys(normalized + view.timestamp_columns))
    if normalized:
        view.sort_column, view.sort_type = normalized[0], "timestamp"
    category = lookup.get("fireblade_category")
    if category is not None and not view.format_rules:
        # Category colours are a fallback presentation only: an explicit profile
        # rule (Hayabusa crit/high/med severity) must not be replaced by them.
        from fireblade.core.timeline_categories import COLORS

        view.format_rules = [
            FormatRule(FilterGroup("and", [Filter(category, "eq", name)]), color)
            for name, color in list(COLORS.items())[:32]
        ]
    view.boolean_columns += [
        i
        for i, h in enumerate(headers)
        if h.startswith("Fireblade_Bool_") and i not in view.boolean_columns
    ]
    order = list(
        dict.fromkeys(lookup[h.casefold()] for h in profile.columns if h.casefold() in lookup)
    )
    order += [i for i in range(len(headers)) if i not in order]
    return view, order


def profile_transformations(profile, headers):
    """Native SQL counterparts of timeline date, MACB and category treatments."""
    from fireblade.core.profile_aliases import FIELD_ALIASES

    lookup = {h.casefold(): h for h in headers}
    aliases = FIELD_ALIASES.get(profile.name, {})
    result = list(profile.transforms)

    def actual(name):
        return lookup.get(name.casefold()) or lookup.get(aliases.get(name, "").casefold())

    def timestamp(name, columns, fmt="invariant", zone_column=None):
        if not all(columns):
            return
        if name.casefold() in lookup and name.casefold() not in {
            h.casefold() for h in profile.signature
        }:
            return  # a previously synthesized plugin timestamp
        target = name if name.casefold() not in lookup else "Fireblade_UTC_" + name
        if target.casefold() in lookup:
            return
        spec = dict(
            name=target,
            operation="timestamp",
            columns=columns,
            format=fmt,
            timezone="UTC",
        )
        if zone_column:
            spec["timezone_column"] = zone_column
        result.append(spec)

    if profile.name in ("SuperTimeline", "Plaso L2T CSV", "L2tTimeline"):
        timestamp("Timestamp", [actual("date"), actual("time")], "mdy", actual("timezone"))
    elif profile.name == "MacTime":
        timestamp("Timestamp", [actual("date")])
    elif profile.name in ("PeScan", "Wisp"):
        pairs = (
            [
                ("CompiledTime", "compiled"),
                ("CreatedTime", "created"),
                ("AccessedTime", "access"),
                ("ModifiedTime", "modify"),
            ]
            if profile.name == "PeScan"
            else [
                ("ModifiedTime", "file mdate"),
                ("AccessedTime", "file adate"),
                ("RecordChangedTime", "mftdate"),
                ("CreatedTime", "file cdate"),
            ]
        )
        for target, date in pairs:
            # These exports encode each timestamp as an adjacent date/time pair;
            # DuckDB disambiguates repeated time-UTC headers with numeric suffixes.
            # Never infer a pair from absolute positions or a non-adjacent time.
            positions = [i for i, header in enumerate(headers) if header.casefold() == date]
            if len(positions) != 1:
                continue
            position = positions[0]
            if position + 1 < len(headers) and re.fullmatch(
                r"time-utc(?:_\d+)?", headers[position + 1], re.I
            ):
                time = headers[position + 1]
                if sum(header.casefold() == time.casefold() for header in headers) == 1:
                    timestamp(target, list(headers[position : position + 2]))
    else:
        for field in profile.timestamp:
            if actual(field):
                timestamp(field, [actual(field)])
    # These plugins explicitly convert textual status fields to booleans.
    # Preserve their exact comparisons in a separate column.
    boolean_field = (
        ("Verified", "Signed")
        if profile.name in ("Sigcheck", "SigcheckTroy")
        else ("Enabled", "enabled")
        if profile.name == "Autoruns"
        else None
    )
    if boolean_field:
        field, expected = boolean_field
        source = actual(field)
        target = "Fireblade_Bool_" + field
        if source and not actual(target):
            quoted = "[" + source.replace("]", "]]") + "]"
            result.append(
                dict(
                    name=target,
                    operation="expression",
                    expression=f"Iif({quoted} = '{expected}', True, False)",
                )
            )
    if actual("macb") and not actual("Fireblade_MACBMask"):
        result.append(dict(name="Fireblade_MACBMask", operation="macb", columns=[actual("macb")]))
    if not actual("Fireblade_Category"):
        if profile.name == "ForensicTimeline" and actual("ArtifactName"):
            result.append(
                dict(
                    name="Fireblade_Category",
                    operation="category",
                    family="forensic",
                    columns=[actual("ArtifactName")],
                )
            )
        elif profile.name == "MacTime" and actual("file name"):
            result.append(
                dict(
                    name="Fireblade_Category",
                    operation="category",
                    family="mactime",
                    columns=[actual("file name")],
                )
            )
        elif profile.name in ("PsortTimeline", "SuperTimeline", "Plaso L2T CSV"):
            description = (
                actual("source_long") if profile.name == "PsortTimeline" else actual("desc")
            )
            source = actual("source")
            detail = actual("sourcetype") or source
            if description and source:
                result.append(
                    dict(
                        name="Fireblade_Category",
                        operation="category",
                        family="plaso",
                        columns=[description, source, detail],
                    )
                )
    return [d for d in result if d["name"].casefold() not in lookup]


def prepare_case_profile(case, enabled=True):
    """Run in the import worker, before the grid can observe a changing schema."""
    if not enabled:
        return None, None, None
    profile = detect_profile(case.headers)
    if profile is None:
        return None, None, None
    definitions = profile_transformations(profile, case.headers)
    if definitions:
        case.add_derived_columns(definitions)
    view, order = profile_view(profile, case.headers)
    case.validate_view(view)
    return profile.name, view, order
