"""Reconstruct bounded property lists from adjacent original text-reader lines."""

from fireblade.core.textreader import KEY_VALUE

TEXT_COLUMNS = {"source", "line", "text", "key", "value"}
MAX_PROPERTY_LINES = 64
PROCESS_FIELDS = {
    "csname",
    "computername",
    "hostname",
    "pscomputername",
    "processid",
    "pid",
    "ppid",
    "parentprocessid",
    "executablepath",
    "processname",
    "commandline",
    "creationdate",
    "processcreationtime",
    "starttimeutc",
    "capturetimeutc",
    "collectiontimeutc",
}
CONFIG_FIELDS = {
    "hostname",
    "computername",
    "csname",
    "servicename",
    "displayname",
    "servicetype",
    "pathname",
    "binarypathname",
    "description",
    "taskname",
    "tasktorun",
    "execute",
}


def where(columns, phase, value):
    if not columns or phase not in ("history", "context"):
        return "", []
    key, cell = columns["key"], columns["value"]
    if phase == "history":
        return f"lower(trim({key})) IN ('pid', 'processid') AND try_cast({cell} AS BIGINT) = ?", [
            value
        ]
    return (
        f"lower(replace(trim({key}), ' ', '')) IN ('pathname','binarypathname','tasktorun','execute') AND contains(lower({cell}), ?)",
        [value],
    )


def _group(lines, row):
    anchor = lines.get(row)
    if not anchor or not anchor[0] or not anchor[1] or not anchor[2]:
        return []
    source, number, _ = anchor
    result = [(row, anchor[2])]
    for step in (-1, 1):
        for distance in range(1, MAX_PROPERTY_LINES + 1):
            index = row + step * distance
            item = lines.get(index)
            if (
                not item
                or item[0] != source
                or item[1] != number + step * distance
                or not item[2].strip()
            ):
                break
            result.append((index, item[2]))
        else:
            return []
    return sorted(result)


def enrich(db, columns, rows, normalize):
    # Fetch each neighborhood once per SQL batch. Contiguous windows usually overlap.
    ranges = []
    for row, _ in rows:
        first, last = row - MAX_PROPERTY_LINES, row + MAX_PROPERTY_LINES
        if ranges and first <= ranges[-1][1] + 1:
            ranges[-1][1] = last
        else:
            ranges.append([first, last])
    conditions = " OR ".join("__row_id BETWEEN ? AND ?" for _ in ranges)
    sql = f"SELECT __row_id, {columns['source']}, try_cast({columns['line']} AS BIGINT), left({columns['text']}, 4097) FROM events WHERE {conditions}"
    with db.cursor() as reader:
        lines = {
            row: (source, number, text or "")
            for row, source, number, text in reader.execute(
                sql, [bound for span in ranges for bound in span]
            ).fetchall()
        }
    for row, values in rows:
        group = _group(lines, row)
        if not group:
            continue
        properties = {}
        offsets = {}
        for index, text in group:
            match = KEY_VALUE.fullmatch(text)
            if not match or len(text) > 4096:
                break
            key = normalize(match[1])
            if key in properties:
                break  # Multiple unseparated objects, even if they repeat a value.
            properties[key] = match[2].strip()
            offsets[key] = index - row
        else:
            if "processid" in properties and {"creationdate", "parentprocessid"}.intersection(
                properties
            ):
                fields = PROCESS_FIELDS
            elif "taskname" in properties or "servicename" in properties:
                fields = CONFIG_FIELDS
            else:
                continue
            for key in fields.intersection(properties):
                if properties[key]:
                    values[key].append(properties[key])
            values["_span"] = [lines[group[0][0]][1], lines[group[-1][0]][1]]
            if properties.get("parentprocessid"):
                values["_parent_offset"] = offsets["parentprocessid"]
