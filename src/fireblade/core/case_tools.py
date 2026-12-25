"""The case, seen through the few questions a chat needs to ask.

The assistant never gets SQL of its own: it names one of four lookups and this module
turns that into a bounded query on the open analysis. Everything is defensive — a case
imported as a plain spreadsheet has none of the columns a Hayabusa case has, and a
missing column must read as "that is not in this case", not as a stack trace.
"""

from __future__ import annotations

ROW_LIMIT = 25
LINE_CHARS = 240

DETAIL_COLUMNS = ("details", "detailsshort", "message", "ruletitle", "description", "value")
HOST_COLUMNS = ("computer", "host", "hostname", "machine")
TIME_COLUMNS = ("timestamp", "timecreated", "time", "datetime", "date")
ID_COLUMNS = ("eventid", "event_id", "id")
SOURCE_COLUMNS = ("evtxfile", "sourcefile", "source", "file", "path")
ARTIFACT_COLUMNS = ("artifact", "artifactkind", "evidence", "kind")


def _clip(value, limit=LINE_CHARS):
    text = " ".join(str(value if value is not None else "").split())
    return text[:limit]


READ_ONLY_VERBS = ("select", "pragma", "describe", "with")


def select_only(sql):
    """The assistant analyses; it never changes a case. Refuse anything but a read."""
    head = " ".join(str(sql).strip().split())[:12].casefold()
    if not head.startswith(READ_ONLY_VERBS):
        raise ValueError("The assistant only reads the case; this statement was refused.")
    return sql


class DetectionText(str):
    """Keep the original first finding alongside its display text."""

    def __new__(cls, text, first):
        value = super().__new__(cls, text)
        value.first_finding = first
        return value


class CaseTools:
    """`query(sql, params)` runs on the interface's connection, on its own thread."""

    def __init__(self, query, findings=None, brief=None, context=None, inventory=None):
        self._run = query
        self.query = self._guarded(query)
        self.findings = findings or (lambda: [])
        self.brief = brief or ""
        self.context = context or (lambda: "")
        # What else the case holds, when the assistant reads one analysis of several.
        self.inventory = inventory or (lambda: "")
        self._columns = None

    def _guarded(self, query):
        def run(sql, params):
            return query(select_only(sql), params)

        return run

    # ------------------------------------------------------------------ reading
    def source_info(self):
        """Return the logical schema and its storage format."""
        if getattr(self, "_source_info", None) is None:
            self._source_info = {}
            try:
                rows = self.query("SELECT value FROM metadata WHERE key='source'", [])
                if rows and rows[0] and rows[0][0]:
                    import json

                    info = json.loads(rows[0][0])
                    if isinstance(info, dict):
                        self._source_info = info
            except Exception:  # noqa: BLE001 - a case without metadata is still a case
                self._source_info = {}
        return self._source_info

    def headers(self):
        return [str(name) for name in self.source_info().get("headers") or []]

    def physical(self):
        """The concrete column names of the view, in order."""
        if getattr(self, "_physical", None) is None:
            self._physical = []
            for sql in (
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name='events' ORDER BY ordinal_position",
                "PRAGMA table_info('events')",
            ):
                try:
                    rows = self.query(sql, [])
                except Exception:  # noqa: BLE001
                    rows = []
                if rows:
                    self._physical = [str(row[0]) for row in rows if row and row[0]]
                    break
        return self._physical

    def labels(self):
        """What each column really is, in the order the rows come back."""
        headers = self.headers()
        from fireblade.core.sparse_union import sparse

        if sparse(self.source_info()):
            return headers
        names = []
        for name in self.physical():
            if name.startswith("__"):
                continue
            index = name[1:]
            if name[:1] == "c" and index.isdigit() and int(index) < len(headers):
                names.append(headers[int(index)])
            else:
                names.append(name)
        return names

    def columns(self):
        """Logical name (casefold) to the column to put in the SQL."""
        if self._columns is None:
            from fireblade.core.sparse_union import column_sql, sparse

            info = self.source_info()
            self._columns = {}
            if sparse(info):
                for index, label in enumerate(self.headers()):
                    column = column_sql(info, index)
                    self._columns.setdefault(label.casefold(), column)
                    self._columns.setdefault(f"c{index}", column)
            else:
                for physical, label in zip(
                    [name for name in self.physical() if not name.startswith("__")], self.labels()
                ):
                    self._columns.setdefault(label.casefold(), physical)
                    self._columns.setdefault(physical.casefold(), physical)
        return self._columns

    def column(self, candidates):
        columns = self.columns()
        for candidate in candidates:
            if candidate in columns:
                return columns[candidate]
        return ""

    def _clock_query(self):
        """The timeline's per-row clock selection and UTC nanosecond order key."""
        from types import SimpleNamespace

        from fireblade.core.sparse_union import column_sql, sparse
        from fireblade.core.timeline import clock_choice_sql, time_candidates

        headers = self.labels()
        info = self.source_info()
        columns = [name for name in self.physical() if not name.startswith("__")]
        candidates = time_candidates(headers)
        if not candidates:
            return None

        def column(index):
            if sparse(info):
                return column_sql(info, index)
            name = '"' + columns[index].replace('"', '""') + '"'
            return f"cast({name} AS VARCHAR)"

        source = SimpleNamespace(headers=headers, info=info, column=column)
        selection, _labels = clock_choice_sql(source, candidates)
        return f"(SELECT *, {selection} AS __clock FROM events) events", "__clock.ns"

    @staticmethod
    def _time_window(stamp, minutes):
        from fireblade.core.timestamps import range_bound

        try:
            center = range_bound(stamp, "UTC")
        except (ValueError, OverflowError):
            return None
        radius = minutes * 60 * 10**9
        return [str(center - radius), str(center + radius)]

    def _time_order(self, key):
        tie = ", __row_id" if "__row_id" in self.physical() else ""
        return key + " ASC NULLS LAST" + tie

    def _count(self, sql, params=()):
        try:
            rows = self.query(sql, list(params))
            return int(rows[0][0]) if rows and rows[0] and rows[0][0] is not None else 0
        except Exception:  # noqa: BLE001 - an unreadable count is zero rows, not a crash
            return 0

    # ------------------------------------------------------------------ brief
    def describe(self):
        return self._with_inventory(self._describe())

    def _with_inventory(self, text):
        try:
            extra = self.inventory() or ""
        except Exception:  # noqa: BLE001 - an inventory is context, never a failure
            extra = ""
        return text + ("\n" + extra if extra else "")

    def _describe(self):
        if self.brief:
            return self.brief
        selected = ""
        try:
            selected = self.context() or ""
        except Exception:  # noqa: BLE001 - a brief is context, never a failure
            selected = ""
        detections = self.findings()
        total = self._count("SELECT count(*) FROM events")
        if not total and not detections:
            return "The case holds no imported rows yet."
        if not total:
            detections_text = self._detections_brief(detections)
            return detections_text or "The case holds no imported rows yet."
        parts = ["%d row(s) in the case." % total]
        host = self.column(HOST_COLUMNS)
        if host:
            rows = self.query(
                "SELECT %s, count(*) FROM events GROUP BY 1 ORDER BY 2 DESC LIMIT 8" % host, []
            )
            if rows:
                parts.append(
                    "Hosts: " + ", ".join("%s (%d)" % (_clip(r[0], 40), r[1]) for r in rows)
                )
        clock = self._clock_query()
        if clock:
            source, key = clock
            rows = self.query(
                f"SELECT arg_min(__clock.raw, {key}), arg_max(__clock.raw, {key}) FROM {source}",
                [],
            )
            if rows and rows[0][0]:
                parts.append("Time span: %s to %s" % (_clip(rows[0][0], 30), _clip(rows[0][1], 30)))
        source = self.column(SOURCE_COLUMNS)
        if source:
            rows = self.query(
                "SELECT %s, count(*) FROM events GROUP BY 1 ORDER BY 2 DESC LIMIT 12" % source, []
            )
            if rows:
                parts.append(
                    "Sources: "
                    + ", ".join(
                        "%s (%d)" % (_clip(str(r[0]).rsplit("\\", 1)[-1], 60), r[1])
                        for r in rows
                        if r[0]
                    )
                )
        if detections:
            counts = {}
            for item in detections:
                level = str(item.get("level") or "unknown")
                counts[level] = counts.get(level, 0) + 1
            parts.append(
                "%d detection(s) loaded, by severity: %s."
                % (
                    len(detections),
                    ", ".join("%d %s" % (count, level) for level, count in counts.items()),
                )
            )
            parts.append("The most severe first:")
            for item in detections[:12]:
                parts.append(
                    "  - %s, %s, on %s, at %s"
                    % (
                        item.get("title", "?"),
                        item.get("level", "?"),
                        item.get("host", "?"),
                        str(item.get("start", ""))[:19],
                    )
                )
        text = "\n".join(parts)
        if selected:
            text += "\n" + selected
        return text

    def _detections_brief(self, detections):
        if not detections:
            return ""
        counts = {}
        for item in detections:
            level = str(item.get("level") or "unknown")
            counts[level] = counts.get(level, 0) + 1
        lines = [
            "%d detection(s) loaded, by severity: %s."
            % (
                len(detections),
                ", ".join("%d %s" % (count, level) for level, count in counts.items()),
            ),
            "The most severe first:",
        ]
        for item in detections[:12]:
            lines.append(
                "  - %s, %s, on %s, at %s"
                % (
                    item.get("title", "?"),
                    item.get("level", "?"),
                    item.get("host", "?"),
                    str(item.get("start", ""))[:19],
                )
            )
        return "\n".join(lines)

    # ------------------------------------------------------------------ lookups
    def call(self, name, arguments):
        if name == "overview":
            text = self.describe()
            return text, 1
        if name == "search":
            return self.search(
                arguments.get("text", ""),
                arguments.get("host", ""),
                arguments.get("event_id", ""),
                int(arguments.get("limit") or 0),
            )
        if name == "findings":
            return self.detections(arguments.get("host", ""), int(arguments.get("limit") or 0))
        if name == "artifact":
            return self.artifact(arguments.get("artifact", ""), int(arguments.get("limit") or 0))
        if name == "around":
            return self.around(
                arguments.get("host", ""),
                arguments.get("time", ""),
                arguments.get("minutes") or 5,
                int(arguments.get("limit") or 0),
            )
        if name == "timeline":
            return self.timeline(arguments.get("host", ""), int(arguments.get("limit") or 0))
        if name == "sequence":
            return self.sequence(
                arguments.get("host", ""),
                arguments.get("time", ""),
                arguments.get("minutes") or 15,
                int(arguments.get("limit") or 0),
            )
        if name == "rare":
            return self.rare(
                arguments.get("column") or arguments.get("text", ""),
                int(arguments.get("limit") or 0),
            )
        if name == "entity":
            return self.entity(arguments.get("text", ""), int(arguments.get("limit") or 0))
        if name == "stats":
            return self.stats(arguments.get("column") or arguments.get("text", ""))
        return "Unknown lookup: %s" % name, 0

    def search(self, text="", host="", event_id="", limit=0):
        text, host, event_id = (text or "").strip(), (host or "").strip(), (event_id or "").strip()
        if not (text or host or event_id):
            return "The lookup had no filter; nothing was read.", 0
        where, params = [], []
        if text:
            detail = self.column(DETAIL_COLUMNS)
            if detail:
                where.append("%s ILIKE ?" % detail)
                params.append("%" + text + "%")
            else:
                return "This case has no text column to search.", 0
        if host:
            column = self.column(HOST_COLUMNS)
            if not column:
                return "This case has no host column for the requested filter.", 0
            where.append("%s ILIKE ?" % column)
            params.append(host)
        if event_id:
            column = self.column(ID_COLUMNS)
            if not column:
                return "This case has no event identifier column for the requested filter.", 0
            where.append("CAST(%s AS VARCHAR) = ?" % column)
            params.append(event_id)
        limit = min(limit or ROW_LIMIT, ROW_LIMIT)
        return self._render(
            "SELECT * FROM events WHERE %s ORDER BY 1 DESC LIMIT %d" % (" AND ".join(where), limit),
            params,
        )

    def artifact(self, kind, limit=0):
        kind = (kind or "").strip()
        if not kind:
            return "No artifact kind was named.", 0
        column = self.column(ARTIFACT_COLUMNS)
        params, where = ["%" + kind + "%"], None
        if column:
            where = "%s ILIKE ?" % column
        else:
            source = self.column(SOURCE_COLUMNS)
            if not source:
                return "This case does not label its rows by artifact.", 0
            where = "%s ILIKE ?" % source
        limit = min(limit or ROW_LIMIT, ROW_LIMIT)
        return self._render(
            "SELECT * FROM events WHERE %s ORDER BY 1 DESC LIMIT %d" % (where, limit),
            params,
            title="%s rows" % kind,
        )

    def detections(self, host="", limit=0):
        items = [
            item
            for item in self.findings()
            if not host or str(item.get("host", "")).casefold() == host.strip().casefold()
        ]
        if not items:
            return "No detection matches.", 0
        # A planner that asks for one row starves its own answer: a page is the floor.
        limit = min(max(limit, 10), 25)
        lines = []
        for item in items[:limit]:
            lines.append(
                "- %s, %s, on %s, at %s%s"
                % (
                    item.get("title", "?"),
                    item.get("level", "?"),
                    item.get("host", "?"),
                    str(item.get("start", ""))[:19],
                    ""
                    if item.get("count") in (1, "1", None)
                    else " (%s occurrences)" % item["count"],
                )
            )
        first = {
            key: items[0].get(key, "") for key in ("title", "level", "host", "start")
        }
        first["start"] = str(first["start"] or "")
        return DetectionText("\n".join(lines), first), len(items[:limit])

    def around(self, host="", timestamp="", minutes=5, limit=0):
        """What else happened on that host in the same few minutes: the first real pivot."""
        clock = self._clock_query()
        if not clock:
            return "This case has no timestamp column.", 0
        source, key = clock
        stamp = str(timestamp or "").strip()
        if not stamp:
            return "No time was given to look around.", 0
        try:
            minutes = max(1, min(int(minutes or 5), 240))
        except (TypeError, ValueError):
            minutes = 5
        params = self._time_window(stamp, minutes)
        if params is None:
            return "Invalid timestamp; give an ISO date or instant.", 0
        where = [f"({key}) BETWEEN cast(? AS HUGEINT) AND cast(? AS HUGEINT)"]
        host_column = self.column(HOST_COLUMNS)
        if host and not host_column:
            return "This case has no host column for the requested filter.", 0
        if host:
            where.append("%s ILIKE ?" % host_column)
            params.append(host)
        limit = min(max(int(limit or 0), 10), ROW_LIMIT)
        return self._render(
            f"SELECT * EXCLUDE (__clock) FROM {source} WHERE "
            + " AND ".join(where)
            + " ORDER BY "
            + self._time_order(key)
            + f" LIMIT {limit}",
            params,
            title="around %s (%d min)" % (stamp, minutes),
        )

    def timeline(self, host="", limit=0):
        """The busiest UTC hours, with events whose source clock could not be read."""
        clock = self._clock_query()
        if not clock:
            return "This case has no timestamp column.", 0
        source, key = clock
        where, params = [], []
        host_column = self.column(HOST_COLUMNS)
        if host and not host_column:
            return "This case has no host column for the requested filter.", 0
        if host:
            where.append("%s ILIKE ?" % host_column)
            params.append(host)
        # Calendar hours do not require TIMESTAMP_NS's limited year range.
        # Round down to microseconds for dates before the epoch, not toward zero.
        micros = (
            f"(({key}) // 1000 - CASE WHEN ({key}) < 0 AND ({key}) % 1000 <> 0 THEN 1 ELSE 0 END)"
        )
        bucket = f"strftime(make_timestamp(cast({micros} AS BIGINT)), '%Y-%m-%d %H:00')"
        sql = (
            f"SELECT {bucket} AS bucket, count(*) FROM {source} "
            + ("WHERE " + " AND ".join(where) if where else "")
            + " GROUP BY 1 ORDER BY (bucket IS NULL) DESC, 2 DESC, bucket LIMIT "
            + str(min(max(int(limit or 0), 10), 40))
        )
        try:
            rows = self.query(sql, params)
        except Exception as error:  # noqa: BLE001
            return "The timeline could not be read: %s" % error, 0
        if not rows:
            return "Nothing matches in this case.", 0
        lines = ["%d busiest hour(s) (UTC):" % sum(stamp is not None for stamp, _ in rows)]
        for stamp, count in rows:
            if stamp is None:
                lines.append("  Undated rows: %s" % count)
                continue
            try:
                bar = "#" * min(40, max(1, int(count)))
            except (TypeError, ValueError):
                bar = "#"
            lines.append("  %s  %-40s %s" % (stamp, bar, count))
        return "\n".join(lines), len(rows)

    def sequence(self, host="", timestamp="", minutes=15, limit=0):
        """The order of events by actual UTC instant, retaining undated rows last."""
        clock = self._clock_query()
        if not clock:
            return "This case has no timestamp column.", 0
        source, key = clock
        where, params = [], []
        host_column = self.column(HOST_COLUMNS)
        if host and not host_column:
            return "This case has no host column for the requested filter.", 0
        if host:
            where.append("%s ILIKE ?" % host_column)
            params.append(host)
        stamp = str(timestamp or "").strip()
        if stamp:
            try:
                minutes = max(1, min(int(minutes or 15), 240))
            except (TypeError, ValueError):
                minutes = 15
            bounds = self._time_window(stamp, minutes)
            if bounds is None:
                return "Invalid timestamp; give an ISO date or instant.", 0
            where.append(f"({key}) BETWEEN cast(? AS HUGEINT) AND cast(? AS HUGEINT)")
            params += bounds
        limit = min(max(int(limit or 0), 15), 25)
        sql = (
            f"SELECT * EXCLUDE (__clock) FROM {source} "
            + ("WHERE " + " AND ".join(where) if where else "")
            + " ORDER BY "
            + self._time_order(key)
            + f" LIMIT {limit}"
        )
        return self._render(sql, params, title="in order (UTC; undated rows last)")

    def rare(self, column="", limit=0):
        """The least frequent values: a process that ran once is where hunting starts."""
        columns = self.columns()
        wanted = str(column or "").strip().casefold()
        name = columns.get(wanted) or self.column(DETAIL_COLUMNS) or self.column(ID_COLUMNS)
        if not name:
            return "This case has no column to count.", 0
        limit = min(max(int(limit or 0), 10), 25)
        sql = (
            "SELECT %s, count(*) FROM events WHERE %s IS NOT NULL GROUP BY 1 "
            "ORDER BY 2 ASC, 1 ASC LIMIT %d" % (name, name, limit)
        )
        try:
            rows = self.query(sql, [])
        except Exception as error:  # noqa: BLE001
            return "The count was refused: %s" % error, 0
        if not rows:
            return "Nothing to count in this case.", 0
        lines = ["rarest values of %s:" % name]
        for value, count in rows:
            lines.append("  %s  (%s)" % (_clip(value, 90), count))
        return "\n".join(lines), len(rows)

    def entity(self, name="", limit=0):
        """Everything one name touches: a host, an account, a path, a binary."""
        needle = str(name or "").strip()
        if not needle:
            return "No name was given to look up.", 0
        columns = [
            self.column(HOST_COLUMNS),
            self.column(DETAIL_COLUMNS),
            self.column(SOURCE_COLUMNS),
        ]
        columns = [column for column in dict.fromkeys(columns) if column]
        if not columns:
            return "This case has no text column to look a name up in.", 0
        where = " OR ".join("%s ILIKE ?" % column for column in columns)
        params = ["%" + needle + "%"] * len(columns)
        limit = min(max(int(limit or 0), 10), ROW_LIMIT)
        time_column = self.column(TIME_COLUMNS)
        order = time_column or "1"
        return self._render(
            "SELECT * FROM events WHERE %s ORDER BY %s LIMIT %d" % (where, order, limit),
            params,
            title="everything about %s" % needle,
        )

    def stats(self, column=""):
        """A column at a glance: how many distinct, how many empty, the range."""
        columns = self.columns()
        requested = str(column or "").strip()
        name = columns.get(requested.casefold())
        if not name:
            return "That column is not in this case.", 0
        try:
            row = self.query(
                "SELECT count(*), count(%s), count(DISTINCT %s), min(%s), max(%s) "
                "FROM events" % (name, name, name, name),
                [],
            )[0]
        except Exception as error:  # noqa: BLE001
            return "The summary was refused: %s" % error, 0
        total, filled, distinct, low, high = row
        return (
            "%s: %s row(s), %s filled, %s distinct, from %s to %s"
            % (requested, total, filled, distinct, _clip(low, 40), _clip(high, 40))
        ), 1

    # ------------------------------------------------------------------ rendering
    def _render(self, sql, params, title=""):
        from fireblade.core.sparse_union import column_sql, sparse

        info = self.source_info()
        if sparse(info):
            header = self.headers()
            preferred = set(
                DETAIL_COLUMNS
                + HOST_COLUMNS
                + TIME_COLUMNS
                + ID_COLUMNS
                + SOURCE_COLUMNS
                + ARTIFACT_COLUMNS
            )
            positions = sorted(
                range(len(header)),
                key=lambda index: (header[index].casefold() not in preferred, index),
            )[:24]
            fields = ", ".join(["__row_id", *(column_sql(info, index) for index in positions)])
            sql = sql.replace("SELECT * EXCLUDE (__clock)", "SELECT " + fields, 1)
            sql = sql.replace("SELECT * FROM", "SELECT " + fields + " FROM", 1)
            labels = [header[index] for index in positions]
        else:
            labels = self.labels()
        try:
            rows = self.query(sql, params)
        except Exception as error:  # noqa: BLE001
            return "The query was refused: %s" % error, 0
        if not rows:
            return "Nothing matches in this case.", 0
        skip = 1 if self.physical()[:1] == ["__row_id"] else 0
        lines = [(title or "rows") + ": %d" % len(rows)]
        if labels:
            lines.append("  " + " | ".join(labels))
        for index, row in enumerate(rows, 1):
            cells = " | ".join(_clip(value, 70) for value in row[skip:])
            lines.append("[%d] %s" % (index, cells))
        return "\n".join(lines), len(rows)
