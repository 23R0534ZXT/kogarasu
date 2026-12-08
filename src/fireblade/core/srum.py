"""Read-only SRUM export for Linux, where SrumECmd cannot run.

SrumECmd loads the Windows ESE library and refuses to start elsewhere. ``dissect.esedb`` reads the
same ``SRUDB.dat`` without it: every table of the database becomes a CSV, with the application and
the user resolved through ``SruDbIdMapTable`` and the timestamp read as a date. The columns are the
database's own (nothing is decoded that the database does not say). The providers SrumECmd also
writes come out with SrumECmd's columns, in its order and under its names (``Id``, ``Timestamp``,
``ExeInfo``, ``Sid``, ``BytesReceived``…), so the same profiles, dates and searches apply whichever
reader produced the table. What the database cannot say — the user name behind a SID (it lives in the
SOFTWARE hive), the description and timestamp of an executable — stays empty rather than guessed. The
other tables keep the database's own columns, with the table named in a ``SRUM_Table`` column.
Decoded timestamps also have their original database values in ``SRUM_Raw_*`` columns.
"""

import csv
from datetime import UTC, datetime, timedelta
from operator import index as integer_index
from pathlib import Path

from fireblade.core.errors import OperationCancelled, job_cancelled

PROVIDERS = {
    "{973F5D5C-1D90-4944-BE8E-24B94231A174}": "NetworkUsage",
    "{DD6636C4-8929-4683-974E-22C046A43763}": "NetworkConnections",
    "{DA73FB89-2BEA-4DDC-86B8-6E048C6DA477}": "EnergyEstimator",
    "{FEE4E14F-02A9-4550-B5CE-5FA2DA202E37}": "EnergyUsage",
    "{FEE4E14F-02A9-4550-B5CE-5FA2DA202E37}LT": "EnergyUsageLongTerm",
    "{D10CA2FE-6FCF-4F6D-848E-B2E99266FA89}": "AppResourceUseInfo",
    "{D10CA2FE-6FCF-4F6D-848E-B2E99266FA86}": "PushNotifications",
    "{5C8CF1C7-7257-4F13-B223-970EF5939312}": "AppTimelineProvider",
    "{7ACBBAA3-D029-4BE4-9A7A-0885927F1D8F}": "VfuProvider",
    "{17F4D97B-F26A-5E79-3A82-90040A47D13D}": "SdpVolumeProvider",
    "{841A7317-3805-518B-C2EA-AD224CB4AF84}": "SdpPhysicalDiskProvider",
    "{DC3D3B50-BB90-5066-FA4E-A5F90DD8B677}": "SdpCpuProvider",
    "{EEE2F477-0659-5C47-EF03-6D6BEFD441B3}": "SdpNetworkProvider",
}


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "hex:" + bytes(value).hex()
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


# What SrumECmd writes for a provider, after its common columns: (table name, columns, where each
# comes from when the database names it differently). A table whose database columns do not cover its
# list stays in the generic export below, so nothing is renamed on a guess.
COMMON = ["Id", "Timestamp", "ExeInfo", "ExeInfoDescription", "ExeTimestamp"]
IDENTITY = ["SidType", "Sid", "UserName", "UserId", "AppId"]
SRUMECMD = {
    "NetworkUsage": (
        "NetworkUsage",
        [
            "BytesReceived",
            "BytesSent",
            "InterfaceLuid",
            "InterfaceType",
            "L2ProfileFlags",
            "L2ProfileId",
            "ProfileName",
        ],
        {"BytesReceived": "BytesRecvd"},
    ),
    "NetworkConnections": (
        "NetworkConnection",
        [
            "ConnectedTime",
            "ConnectStartTime",
            "InterfaceLuid",
            "InterfaceType",
            "L2ProfileFlags",
            "L2ProfileId",
            "ProfileName",
        ],
        {},
    ),
    "PushNotifications": (
        "PushNotification",
        ["NetworkType", "NotificationType", "PayloadSize"],
        {},
    ),
    "AppResourceUseInfo": (
        "AppResourceUseInfo",
        [
            "BackgroundBytesRead",
            "BackgroundBytesWritten",
            "BackgroundContextSwitches",
            "BackgroundCycleTime",
            "BackgroundNumberOfFlushes",
            "BackgroundNumReadOperations",
            "BackgroundNumWriteOperations",
            "FaceTime",
            "ForegroundBytesRead",
            "ForegroundBytesWritten",
            "ForegroundContextSwitches",
            "ForegroundCycleTime",
            "ForegroundNumberOfFlushes",
            "ForegroundNumReadOperations",
            "ForegroundNumWriteOperations",
        ],
        {},
    ),
    "EnergyUsage": (
        "EnergyUsage",
        [
            "IsLt",
            "ConfigurationHash",
            "EventTimestamp",
            "StateTransition",
            "ChargeLevel",
            "CycleCount",
            "DesignedCapacity",
            "FullChargedCapacity",
            "ActiveAcTime",
            "ActiveDcTime",
            "ActiveDischargeTime",
            "ActiveEnergy",
            "CsAcTime",
            "CsDcTime",
            "CsDischargeTime",
            "CsEnergy",
        ],
        {},
    ),
    "EnergyUsageLongTerm": (
        "EnergyUsage",
        [
            "IsLt",
            "ConfigurationHash",
            "EventTimestamp",
            "StateTransition",
            "ChargeLevel",
            "CycleCount",
            "DesignedCapacity",
            "FullChargedCapacity",
            "ActiveAcTime",
            "ActiveDcTime",
            "ActiveDischargeTime",
            "ActiveEnergy",
            "CsAcTime",
            "CsDcTime",
            "CsDischargeTime",
            "CsEnergy",
        ],
        {},
    ),
}
# Present in the database's own columns under another name, or computed from one that is present.
COMPUTED = {"IsLt", "InterfaceType", "ProfileName"}
# The interface types (IANA ifType, the top 16 bits of the interface LUID) a reader names.
INTERFACE_TYPES = {6: "Ethernet", 24: "SoftwareLoopback", 71: "IEEE80211", 131: "Tunnel"}
WELL_KNOWN_SIDS = {
    "S-1-5-18": "LOCAL SYSTEM",
    "S-1-5-19": "LOCAL SERVICE",
    "S-1-5-20": "NETWORK SERVICE",
    "S-1-5-32-544": "Administrators",
}


def srumecmd_layout(provider, columns):
    """The SrumECmd table this provider is written as, or None when the database cannot fill it."""
    entry = SRUMECMD.get(provider)
    if entry is None:
        return None
    name, wanted, aliases = entry
    present = set(columns)
    for column in wanted:
        if column in COMPUTED:
            continue
        if aliases.get(column, column) not in present:
            return None
    return name, wanted, aliases


def srumecmd_row(layout, number, values, stamp, application, user, is_long_term=False):
    """One record as SrumECmd writes it: its columns, its order, empty where the database is silent."""
    _name, wanted, aliases = layout
    sid = user if str(user).startswith("S-1-") else ""
    sid_type = "" if not sid else ("WellKnown" if sid in WELL_KNOWN_SIDS else "UnknownOrUserSid")
    row = {
        "Id": values.get("AutoIncId", number),
        "Timestamp": stamp,
        "ExeInfo": application,
        "ExeInfoDescription": "",
        "ExeTimestamp": "",
        "SidType": sid_type,
        "Sid": sid,
        "UserName": WELL_KNOWN_SIDS.get(sid, ""),
        "UserId": values.get("UserId"),
        "AppId": values.get("AppId"),
    }
    for column in wanted:
        source = aliases.get(column, column)
        if column == "IsLt":
            row[column] = "True" if is_long_term else "False"
        elif column == "InterfaceType":
            luid = values.get("InterfaceLuid")
            try:
                kind = (int(luid) >> 48) & 0xFFFF
                row[column] = INTERFACE_TYPES.get(kind, str(kind))
            except (TypeError, ValueError):
                row[column] = ""
        elif column == "ProfileName":
            row[column] = ""
        else:
            row[column] = values.get(source)
    return [_cell(row[name]) for name in COMMON + IDENTITY + wanted]


def srumecmd_header(layout):
    return COMMON + IDENTITY + layout[1]


def _records(table, warn):
    """A damaged page may end one table's iterator without invalidating other tables."""
    try:
        for number, record in enumerate(table.records(), 1):
            if job_cancelled():
                raise OperationCancelled()
            yield number, record
    except OperationCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - retain records already read
        warn(f"{table.name}: {exc}")


def _id_map(tables, warn):
    # Read each mapping independently; a corrupt application mapping must not
    # prevent us reading the remaining mappings or any provider records.
    from dissect.util.sid import read_sid

    identities = {}
    table = next((table for table in tables if table.name == "SruDbIdMapTable"), None)
    if table is None:
        warn("SRUM identity map (SruDbIdMapTable) is missing")
        return identities
    for number, record in _records(table, warn):
        try:
            index = record.get("IdIndex")
            blob = record.get("IdBlob")
            kind = record.get("IdType")
            if not blob:
                identities[index] = ""
            elif kind in (0, 1, 2):
                identities[index] = blob.decode("utf-16-le").rstrip("\x00")
            else:
                identities[index] = read_sid(bytes(blob))
        except Exception as exc:  # noqa: BLE001 - one identity can be unreadable
            warn(f"{table.name} record {number}: {exc}")
    return identities


def _decoded_time(value, convert, warn, context):
    if value is None or isinstance(value, datetime):
        return value
    try:
        return convert(value)
    except (ValueError, TypeError, OSError, ArithmeticError) as exc:
        warn(f"{context}: {exc}")
        return value  # retain the database's value when it cannot be interpreted


def _filetime_text(value):
    """Format 100 ns FILETIME ticks without a lossy floating point conversion."""
    ticks = integer_index(value)
    if ticks < 0:
        raise ValueError("Invalid FILETIME")
    seconds, fraction = divmod(ticks, 10_000_000)
    date = datetime(1601, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds)
    stamp = date.isoformat(timespec="seconds")
    if not fraction:
        return stamp
    return stamp[:-6] + f".{fraction:07d}" + stamp[-6:]


def _resolve_identity(index, identities, warn, context):
    if index is None:
        return ""
    try:
        return identities[index]
    except (KeyError, TypeError):
        warn(f"{context}: unmapped identity {index}")
        return ""


def parse(source, output, progress=lambda _: None):
    from dissect.esedb import EseDB
    from dissect.esedb.tools.sru import NATIVE_TYPE_MAP, SKIP_TABLES
    from dissect.util.ts import oatimestamp, wintimestamp

    source, output = Path(source), Path(output)
    warnings, outputs = [], []
    warning_count = 0

    def warn(message):
        nonlocal warning_count
        warning_count += 1
        if len(warnings) < 50:
            warnings.append(message)

    with source.open("rb") as stream:
        db = EseDB(stream)
        if int(db.header.dbstate) != 3:
            warn("SRUM database was not cleanly closed; no transaction logs were replayed")
        tables = db.tables()
        identities = _id_map(tables, warn)
        for index, table in enumerate(tables):
            if job_cancelled():
                raise OperationCancelled()
            if table.name in SKIP_TABLES or table.name.startswith("MSys"):
                continue
            provider = table.name.upper()
            label = PROVIDERS.get(provider, table.name)
            progress("SRUM : " + label)
            columns = [column.name for column in table.columns]
            layout = srumecmd_layout(label, columns)
            if layout is not None:
                label = layout[0]
            target = output / f"SRUM-{index:03d}-{label}.csv"
            rows = 0
            with target.open("x", encoding="utf-8", newline="") as outgoing:
                writer = csv.writer(outgoing)
                leading = ["SRUM_Table", "SRUM_Record", "Timestamp", "Application", "User"]
                rest = [name for name in columns if name not in ("AppId", "UserId", "TimeStamp")]
                extras = []
                conversions = NATIVE_TYPE_MAP.get(provider, {})
                raw_times = [name for name in columns if name == "TimeStamp" or name in conversions]
                if layout is not None:
                    header = srumecmd_header(layout)
                    _name, wanted, aliases = layout
                    consumed = {"AutoIncId", "TimeStamp", "AppId", "UserId"}
                    consumed.update(
                        aliases.get(column, column) for column in wanted if column not in COMPUTED
                    )
                    # A newer provider can include extra fields not defined by
                    # SrumECmd. Keep them after the compatible leading columns.
                    extras = [name for name in columns if name not in consumed]
                    extra_headers = []
                    used_headers = {name.casefold() for name in header}
                    for name in extras:
                        extra_header = name
                        while extra_header.casefold() in used_headers:
                            extra_header = "SRUM_Raw_" + extra_header
                        extra_headers.append(extra_header)
                        used_headers.add(extra_header.casefold())
                    header = header + extra_headers
                else:
                    header = (
                        leading + rest + [name for name in ("AppId", "UserId") if name in columns]
                    )
                # Keep the OLE date's stored bits and the FILETIME integer
                # alongside the date interpretation, even when the datetime
                # representation cannot express every source tick.
                used_headers = {name.casefold() for name in header}
                raw_headers = []
                for name in raw_times:
                    raw_header = "SRUM_Raw_" + name
                    while raw_header.casefold() in used_headers:
                        raw_header = "SRUM_Raw_" + raw_header
                    raw_headers.append(raw_header)
                    used_headers.add(raw_header.casefold())
                writer.writerow(header + raw_headers)
                for number, record in _records(table, warn):
                    values = {}
                    for name in columns:
                        try:
                            values[name] = record.get(name)
                        except Exception as exc:  # noqa: BLE001 - a column that cannot be read
                            values[name] = None
                            warn(f"{label} record {number}, {name}: {exc}")

                    context = f"{label} record {number}"
                    stamp = _cell(
                        _decoded_time(
                            values.get("TimeStamp"),
                            oatimestamp,
                            warn,
                            f"{context}, TimeStamp",
                        )
                    )
                    application, user = (
                        _resolve_identity(values.get(name), identities, warn, f"{context}, {name}")
                        for name in ("AppId", "UserId")
                    )
                    raw_values = [_cell(values.get(name)) for name in raw_times]
                    for name, convert in conversions.items():
                        if name in values:
                            values[name] = _decoded_time(
                                values[name],
                                _filetime_text if convert is wintimestamp else convert,
                                warn,
                                f"{context}, {name}",
                            )
                    if layout is not None:
                        writer.writerow(
                            srumecmd_row(
                                layout,
                                number,
                                values,
                                stamp,
                                application,
                                user,
                                is_long_term=provider.endswith("LT"),
                            )
                            + [_cell(values.get(name)) for name in extras]
                            + raw_values
                        )
                        rows += 1
                        continue
                    writer.writerow(
                        [label, number, stamp, application, user]
                        + [_cell(values.get(name)) for name in rest]
                        + [
                            _cell(values.get(name))
                            for name in ("AppId", "UserId")
                            if name in columns
                        ]
                        + raw_values
                    )
                    rows += 1
            if rows:
                outputs.append(dict(csv=str(target), table=label, rows=rows))
            else:
                target.unlink()
    if warning_count > len(warnings):
        warnings.append(f"{warning_count - len(warnings)} additional warnings not shown")
    if not outputs:
        detail = "; " + "; ".join(warnings[:3]) if warnings else ""
        raise ValueError("SRUM database without any record" + detail)
    return dict(warnings=warnings, outputs=outputs)
