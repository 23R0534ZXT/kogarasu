"""Installed declarative profile precedence, transformations and filters."""

import json

from fireblade.core.engine import Case
from fireblade.core.models import Filter, View
from fireblade.core.profile_plugins import load_plugins
from fireblade.core.profiles import detect_profile, prepare_case_profile, profile_transformations


def install(tmp_path, monkeypatch, profile, filename="new.json"):
    directory = tmp_path / "plugins"
    directory.mkdir(exist_ok=True)
    (directory / filename).write_text(json.dumps(profile), encoding="utf-8")
    monkeypatch.setenv("FIREBLADE_PLUGINS", str(directory))
    return directory


def test_personal_profile_overrides_a_more_specific_builtin(tmp_path, monkeypatch):
    headers = (
        "RecordNumber,EventRecordId,TimeCreated,EventId,Level,Provider,Channel,ProcessId,"
        "ThreadId,Computer,ChunkNumber,UserId,MapDescription,UserName,RemoteHost,PayloadData1,"
        "PayloadData2,PayloadData3,PayloadData4,PayloadData5,PayloadData6,ExecutableInfo,"
        "HiddenRecord,SourceFile,Keywords,ExtraDataOffset,Payload,RenderingInfo"
    ).split(",")
    # Actual native EVTX output shape. A user layout commonly declares only the
    # columns it cares about. It must override the catalogue by documented priority.
    assert detect_profile(headers).name == "EvtxECmd"
    install(
        tmp_path,
        monkeypatch,
        {
            "name": "Personal event view",
            "signature": ["Provider", "Channel", "EventId"],
            "timestamp": ["TimeCreated"],
            "columns": ["Provider", "EventId", "TimeCreated"],
        },
    )
    assert detect_profile(headers).name == "Personal event view"


def test_explicit_profile_timestamp_transform_takes_precedence_over_default(tmp_path, monkeypatch):
    install(
        tmp_path,
        monkeypatch,
        {
            "name": "Precise local export",
            "signature": ["Epoch", "Label"],
            "timestamp": ["Epoch"],
            "columns": ["Label", "Epoch"],
            "transforms": [
                {
                    "name": "Fireblade_UTC_Epoch",
                    "operation": "timestamp",
                    "columns": ["Epoch"],
                    "format": "unix_s",
                }
            ],
        },
    )
    source = tmp_path / "events.csv"
    original = b"Epoch,Label\n0.123456799,second\n0.123456701,first\n"
    source.write_bytes(original)
    case = Case(tmp_path / "analysis.timeline")
    try:
        case.import_csv(source)
        name, view, order = prepare_case_profile(case)
        assert name == "Precise local export"
        assert case.headers == ["Epoch", "Label", "Fireblade_UTC_Epoch"]
        assert order == [1, 0, 2]
        assert view.sort_column == 2 and view.sort_type == "timestamp"
        assert case.page(view) == [
            (2, "0.123456701", "first", "1970-01-01T00:00:00.123456701Z"),
            (1, "0.123456799", "second", "1970-01-01T00:00:00.123456799Z"),
        ]
        assert [
            row[0]
            for row in case.page(
                View(filters=[Filter(2, "date_after", "1970-01-01T00:00:00.123456701Z")])
            )
        ] == [1]
        assert profile_transformations(detect_profile(case.headers), case.headers) == []
        assert case.info["headers"] == ["Epoch", "Label"] and source.read_bytes() == original
    finally:
        case.close()


def test_duplicate_transform_output_names_are_reported_at_load_time(tmp_path, monkeypatch):
    directory = install(
        tmp_path,
        monkeypatch,
        {
            "name": "Duplicate display field",
            "signature": ["Epoch"],
            "transforms": [
                {"name": "UTC", "operation": "timestamp", "columns": ["Epoch"], "format": "unix_s"},
                {
                    "name": "utc",
                    "operation": "timestamp",
                    "columns": ["Epoch"],
                    "format": "unix_ms",
                },
            ],
        },
    )
    plugins, errors = load_plugins(directory)
    assert not plugins and len(errors) == 1
    assert "new.json" in errors[0]


def test_analyzemft_repeated_filename_timestamps_stay_bound_to_their_own_group(tmp_path):
    import csv

    from fireblade.core.tle_layout import read_tle_layout

    # The documented AnalyzeMft export repeats FN column names for four
    # filename attributes. Each attribute has four independent timestamp values.
    headers = (
        "record number,good,active,record type,sequence number,parent file rec. #,"
        "parent file rec. seq. #,filename #1,std info creation date,std info modification date,"
        "std info access date,std info entry date,fn info creation date,fn info modification date,"
        "fn info access date,fn info entry date,object id,birth volume id,birth object id,"
        "birth domain id,filename #2,fn info creation date,fn info modify date,fn info access date,"
        "fn info entry date,filename #3,fn info creation date,fn info modify date,fn info access date,"
        "fn info entry date,filename #4,fn info creation date,fn info modify date,fn info access date,"
        "fn info entry date,standard information,attribute list,filename,object id,volume name,"
        "volume info,data,index root,index allocation,bitmap,reparse point,ea information,ea,"
        "property set,logged utility stream,log/notes,stf fn shift,usec zero,ads"
    ).split(",")
    row = [""] * len(headers)
    row[0] = "17"
    fields = ["Created", "Modified", "Accessed", "EntryDate"]
    expected = {}
    for number in range(1, 5):
        marker = headers.index(f"filename #{number}")
        row[marker] = f"file-{number}.txt"
        # The first group follows the four standard-information dates.
        date_start = marker + (5 if number == 1 else 1)
        for i, field in enumerate(fields):
            raw = f"2026-01-{number:02d} 0{i}:00:01.1234567"
            row[date_start + i] = raw
            expected[f"FileName{field}{number if number > 1 else ''}"] = (
                raw.replace(" ", "T") + "00Z"
            )
    for i, field in enumerate(fields):
        row[headers.index("std info creation date") + i] = f"2026-02-01 0{i}:00:01.7654321"
        expected["StdInfo" + field] = f"2026-02-01T0{i}:00:01.765432100Z"
    source = tmp_path / "mft.csv"
    with source.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerow(row)
    before = source.read_bytes()
    case = Case(tmp_path / "case.timeline")
    try:
        case.import_csv(source)
        layout_path = tmp_path / "mft.layout"
        columns = "".join(
            f'<property name="Item{number}"><property name="Name">colFileNameCreated'
            f"{number if number > 1 else ''}</property></property>"
            for number in range(1, 5)
        )
        layout_path.write_text(
            f'<XtraSerializer><property name="Columns">{columns}</property>'
            '<property name="ActiveFilterString">[FileNameCreated2] = #2026-01-02 00:00:01.1234567#'
            "</property></XtraSerializer>"
        )
        raw_layout = read_tle_layout(layout_path, case.headers)
        assert [item["column"] for item in raw_layout.columns] == [
            headers.index(f"filename #{number}") + (5 if number == 1 else 1)
            for number in range(1, 5)
        ]
        assert case.count(raw_layout.view) == 1

        name, view, _ = prepare_case_profile(case)
        assert name == "AnalyzeMft"
        values = dict(zip(case.headers, case.page(View())[0][1:]))
        assert {key: values[key] for key in expected} == expected
        assert all(case.headers.index(key) in view.timestamp_columns for key in expected)
        layout = read_tle_layout(layout_path, case.headers)
        assert [case.headers[item["column"]] for item in layout.columns] == [
            "FileNameCreated",
            "FileNameCreated2",
            "FileNameCreated3",
            "FileNameCreated4",
        ]
        assert case.count(layout.view) == 1
        assert source.read_bytes() == before
    finally:
        case.close()
