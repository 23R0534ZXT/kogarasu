"""All identifiers are generated; user values are always bound parameters.

One serialized DuckDB connection per case. Call expensive operations from workers;
interrupt() is intentionally callable from another thread without the query lock.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import duckdb

from fireblade.core import csv_chunks
from fireblade.core.conditions import compile_condition, validate_format_rules
from fireblade.core.errors import OperationCancelled, job_cancelled
from fireblade.core.models import Filter, FilterGroup, SortKey, View
from fireblade.core.settings import Settings
from fireblade.core.summaries import (
    BOOKMARK_GROUP_COLUMN,
    TAG_GROUP_COLUMN,
    group_expression,
    group_order,
    summary_expressions,
)
from fireblade.core.timestamps import stat_time


def _provenance_headers(headers, names, reserved=()):
    """Append addressable provenance labels while retaining source positions."""
    headers = list(headers)
    occupied = {name.casefold() for name in (*headers, *reserved)}
    for name in names:
        candidate, number = name, 1
        while candidate.casefold() in occupied:
            candidate = f"{name}_{number}"
            number += 1
        headers.append(candidate)
        occupied.add(candidate.casefold())
    return headers


class Case:
    PAGE_SIZE = Settings().page_size

    def __init__(
        self,
        path: str | Path,
        memory_mb=None,
        threads=None,
        settings=None,
        read_only=False,
        *,
        shared_read=False,
        _new_connection=None,
    ):
        self.settings = settings or Settings()
        overrides = {}
        if memory_mb is not None:
            overrides["memory_mb"] = memory_mb
        if threads is not None:
            overrides["threads"] = threads
        self.settings = replace(self.settings, **overrides)
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self._interrupt_lock = threading.Lock()
        self._finalizing_transaction = False
        self.cancelled = threading.Event()
        self._page_cache_key = None
        self._meridiem_columns = {}
        self._bookmark_revision = 0
        self._outline_key = None
        self._source_index_tried = False
        self._read_only = read_only or shared_read
        self._plugin_object_session = None
        self._plugin_object_lock = threading.RLock()
        self._operation_depth = 0
        self._plugin_sessions = []
        self._plugin_functions = {}
        self._saved_function_types = {}
        self.plugin_restore_errors = []
        from fireblade.core.analysis_storage import connect_analysis

        self.db = (
            _new_connection
            if _new_connection is not None
            else connect_analysis(
                self.path,
                read_only=read_only and not shared_read,
                allow_empty_import=not self._read_only,
            )
        )
        self.db.execute(f"SET memory_limit='{self.settings.memory_mb}MB'")
        self.db.execute(f"SET threads={self.settings.effective_threads}")
        self.db.execute("SET enable_progress_bar=false")
        self.db.execute("SET TimeZone='UTC'")
        self.db.execute("SET preserve_insertion_order=true")
        # DuckDB connections sharing a file must agree on its open mode. A read
        # transaction enforces read-only access while the Host grid can still write.
        if shared_read:
            self.db.execute("BEGIN TRANSACTION READ ONLY")
        # DuckDB defaults to <database>.tmp, which remains available after
        # revoking external access on an existing analysis.
        self._plugin_udf = False
        self.headers: list[str] = []
        if (
            _new_connection is None
            and self.db.execute(
                "SELECT count(*) FROM information_schema.tables WHERE table_name='metadata'"
            ).fetchone()[0]
        ):
            self.info = json.loads(
                self.db.execute("SELECT value FROM metadata WHERE key='source'").fetchone()[0]
            )
            self.headers = list(self.info["headers"])
            row = self.db.execute("SELECT value FROM metadata WHERE key='derived'").fetchone()
            self.derived = json.loads(row[0]) if row else []
            provenance_names = [
                name
                for key, name in (
                    ("artifact", "Fireblade_ArtifactSource"),
                    ("parser", "Fireblade_Parser"),
                )
                if self.info.get(key)
            ]
            if provenance_names and self.headers[-len(provenance_names) :] == provenance_names:
                # 0.18.0 could append duplicate labels. Repair the display schema
                # in memory, retaining the original acquisition metadata/sessions.
                self.headers = _provenance_headers(
                    self.headers[: -len(provenance_names)],
                    provenance_names,
                    [d["name"] for d in self.derived],
                )
            self.headers += [d["name"] for d in self.derived]
            self.migrate_bookmarks()
            from fireblade.core.plugin_registry import restore_functions

            try:
                restore_functions(self)
            except BaseException:
                self.close()
                raise
        else:
            self.info = {}
            self.derived = []

    @classmethod
    @contextmanager
    def small_collection_writer(cls, target, settings):
        from fireblade.core.analysis_storage import new_small_database

        settings = settings or Settings()
        with new_small_database(target, settings.effective_threads) as (staged, connection):
            case = cls(staged, settings=settings, _new_connection=connection)
            try:
                yield case
            finally:
                case.close()

    def matches_source_info(self, source_info):
        """A legacy Host workbook could store its display label only in the session."""
        if (
            self.info.get("format") in ("xlsx", "xlsm", "xls")
            and "label" not in self.info
            and isinstance(source_info, dict)
            and "label" in source_info
        ):
            source_info = {key: value for key, value in source_info.items() if key != "label"}
        return self.info == source_info

    @property
    def expression_functions(self):
        return self._saved_function_types | {
            name: session.types.get(name, "text")
            for name, session in self._plugin_functions.items()
            if session.process.poll() is None
        }

    def close(self):
        with self.lock:
            if self._plugin_object_session:
                self._plugin_object_session.close()
                self._plugin_object_session = None
            for session in self._plugin_sessions:
                session.close()
            self._plugin_sessions.clear()
            self._plugin_functions.clear()
            self.db.close()

    def interrupt(self):
        with self._interrupt_lock:
            self.cancelled.set()
            if not self._finalizing_transaction:
                self.db.interrupt()

    @contextmanager
    def finalizing_transaction(self):
        """Allow rollback to finish; a commit already in progress finishes too."""
        with self._interrupt_lock:
            self._finalizing_transaction = True
        try:
            yield
        finally:
            with self._interrupt_lock:
                self._finalizing_transaction = False

    def check_cancelled(self):
        if self.cancelled.is_set() or job_cancelled():
            raise OperationCancelled()

    @contextmanager
    def serial_query_threads(self):
        """Wide external sorts need one spill workspace within a small budget."""
        self.db.execute("SET threads=1")
        try:
            yield
        finally:
            with self.finalizing_transaction():
                self.db.execute(f"SET threads={self.settings.effective_threads}")

    @contextmanager
    def operation(self, final_check=True):
        """Serialize reads/writes and normalize DuckDB's expected interruption.

        New operations can run after cancellation. Read results are checked before
        returning; mutations check before their explicit commit/replace instead.
        """
        with self.lock:
            self._operation_depth += 1
            self.cancelled.clear()
            try:
                self.check_cancelled()
                yield
                if final_check:
                    self.check_cancelled()
            except duckdb.InterruptException as exc:
                raise OperationCancelled() from exc
            except duckdb.Error as exc:
                # Python UDF exceptions are wrapped by DuckDB as InvalidInputException.
                if self.cancelled.is_set() or job_cancelled():
                    raise OperationCancelled() from exc
                raise
            finally:
                self._operation_depth -= 1
                if self._operation_depth == 0 and self._plugin_object_session:
                    try:
                        self.check_cancelled()
                        self._plugin_object_session.clear_handles()
                    except BaseException:
                        self._plugin_object_session.close()
                        self._plugin_object_session = None

    @contextmanager
    def utf8_input(self, source, encoding):
        utf8 = encoding.lower() in ("utf-8", "utf8", "utf-8-sig")
        # PowerShell Export-Csv can prepend a #TYPE metadata line. Detect it
        # only at the beginning; ordinary data records starting #TYPE survive.
        with source.open(
            encoding="utf-8-sig" if utf8 else encoding, newline="", errors="strict"
        ) as probe:
            from fireblade.core.csv_preamble import preamble_lines

            skip_lines = preamble_lines(probe)
        if utf8 and not skip_lines:
            yield source
            return
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="",
                suffix=".csv",
                dir=self.path.parent,
                delete=False,
            ) as out:
                temporary = Path(out.name)
                with source.open(
                    encoding="utf-8-sig" if utf8 else encoding, newline="", errors="strict"
                ) as incoming:
                    for _ in range(skip_lines):
                        incoming.readline()
                    while chunk := incoming.read(1024 * 1024):
                        self.check_cancelled()
                        out.write(chunk)
            yield temporary
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    @property
    def sparse(self):
        from fireblade.core.sparse_union import sparse

        return sparse(self.info)

    def _storage_column(self, index):
        from fireblade.core.sparse_union import column_sql

        return column_sql(self.info, index)

    def column(self, index):
        if type(index) is not int or not 0 <= index < len(self.headers):
            raise ValueError("Colonne invalide")
        return self._storage_column(index)

    @staticmethod
    def validate_single_column_header(path):
        """Do not silently flatten a malformed multi-column CSV during sniffing."""
        with path.open(encoding="utf-8-sig", newline="") as incoming:
            for separator in (",", ";", "\t", "|"):
                incoming.seek(0)
                try:
                    header = next(
                        (
                            row
                            for row in csv.reader(incoming, delimiter=separator, strict=True)
                            if row
                        ),
                        [],
                    )
                except csv.Error as exc:
                    raise ValueError(
                        "Détection CSV ambiguë. Choisissez le séparateur dans Options du CSV."
                    ) from exc
                if len(header) > 1:
                    raise ValueError(
                        "La détection automatique n’a pas trouvé de séparateur cohérent. Choisissez le séparateur dans Options du CSV."
                    )

    def _csv_separator(self, scan_path, skiprows):
        """Use the native reader's dialect for validation and any bounded queries."""
        return self.db.execute(
            "SELECT Delimiter FROM sniff_csv(?, header=true, skip=?, comment='', hive_partitioning=false, "
            "quote='\"', escape='\"', sample_size=20480, strict_mode=true, "
            "ignore_errors=false, null_padding=false, all_varchar=true)",
            [scan_path, skiprows],
        ).fetchone()[0]

    def _fallback_csv_separator(self, path, skiprows):
        """If native sniffing itself exhausts memory, use complete header records."""
        with path.open(encoding="utf-8-sig", newline="") as incoming:
            for _ in range(skiprows):
                incoming.readline()
            sample = incoming.read(65536)
        try:
            return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
        except csv.Error:
            candidates = []
            for delimiter in (",", ";", "\t", "|"):
                self.check_cancelled()
                with path.open(encoding="utf-8-sig", newline="") as incoming:
                    try:
                        header = next(
                            (
                                record
                                for record in csv.reader(incoming, delimiter=delimiter, strict=True)
                                if record
                            ),
                            [],
                        )
                    except csv.Error:
                        continue
                    if len(header) > 1:
                        candidates.append(delimiter)
            if len(candidates) > 1:
                raise ValueError(
                    "Détection CSV ambiguë. Choisissez le séparateur dans Options du CSV."
                ) from None
            return candidates[0] if candidates else ","

    def _validate_csv_records(self, path, separator, progress):
        """Check complete quoted records and detect physically empty data records."""
        csv.field_size_limit(max(csv.field_size_limit(), 16 * 1024 * 1024))
        blank = False
        width = None
        with path.open(encoding="utf-8-sig", newline="") as quoted:
            reader = csv.reader(quoted, delimiter=separator, strict=True)
            try:
                for position, record in enumerate(reader):
                    if record:
                        if width is None:
                            width = len(record)
                        elif len(record) != width:
                            raise ValueError(
                                f"CSV incohérent à la ligne physique {reader.line_num} : "
                                f"{len(record)} colonnes au lieu de {width}"
                            )
                    elif width is not None:
                        blank = True
                    if position % 1024 == 0:
                        self.check_cancelled()
                    if position and position % 100000 == 0:
                        progress(f"Validating CSV · {position:,} records checked…")
            except csv.Error as exc:
                raise ValueError(
                    f"CSV quoting is invalid near line {reader.line_num}: {exc}"
                ) from exc
        return blank

    def _rollback_import(self):
        """A failed checkpointed import must not leave committed partial events."""
        with self.finalizing_transaction():
            try:
                self.db.execute("ROLLBACK")
            except duckdb.TransactionException:
                # BEGIN may itself have failed; preserve the original error.
                pass
            if self.streaming_chunks:
                # Only the new import owns this table. Existing analyses were
                # refused before BEGIN, and source evidence is never changed.
                self.db.execute("DROP TABLE IF EXISTS events")
                self.streaming_chunks = 0

    def import_csv(
        self,
        source,
        delimiter=None,
        encoding="utf-8",
        progress=lambda _: None,
        provenance=None,
        *,
        source_fingerprint=None,
    ):
        return self._import_table(
            source,
            delimiter,
            encoding,
            progress,
            provenance=provenance,
            source_fingerprint=source_fingerprint,
        )

    def import_excel(self, source, sheet, progress=lambda _: None, *, label=None, on_progress=None):
        """Import one worksheet with optional structured row and indexing progress."""
        provenance = {"label": label} if label is not None else None
        return self._import_table(
            source,
            ",",
            "utf-8",
            progress,
            sheet=sheet,
            provenance=provenance,
            on_sheet_progress=on_progress,
        )

    def _import_table(
        self,
        source,
        delimiter,
        encoding,
        progress,
        sheet=None,
        provenance=None,
        *,
        on_sheet_progress=None,
        source_fingerprint=None,
    ):
        source = Path(source).resolve()
        if self.headers:
            raise ValueError("Ce dossier contient déjà un import")
        with self.operation(final_check=False):
            # Hash before and after parsing detects source changes during acquisition.
            progress("Calcul SHA-256 de la source…")

            def digest():
                h = hashlib.sha256()
                with source.open("rb") as f:
                    while chunk := f.read(4 * 1024 * 1024):
                        self.check_cancelled()
                        h.update(chunk)
                return h.hexdigest()

            before = source.stat()
            # A generated table's local filesystem clocks do not describe the
            # original artifact. Its producer supplies the evidence clocks.
            direct_times = {}
            if not provenance or not {"artifact", "working_path"}.intersection(provenance):
                direct_times = dict(
                    collected=datetime.now(UTC).isoformat(),
                    created=stat_time(before, "st_birthtime"),
                    modified=stat_time(before, "st_mtime"),
                    accessed=stat_time(before, "st_atime"),
                )
            # Native collections already inspected the exact same source while
            # acquiring its identity for de-duplication. Use that initial hash
            # only after checking its file identity and CSV dialect. The final
            # full hash below still verifies every byte read by the import.
            fingerprint = source_fingerprint or csv_chunks.inspect_source(
                source, delimiter, self.check_cancelled
            )
            if not fingerprint.matches(source, delimiter, before):
                raise ValueError("Le fichier source a changé avant l’import")
            sha = fingerprint.sha256
            needs_validation = fingerprint.needs_validation
            if encoding == "auto":
                from fireblade.core.encodings import bom_encoding

                encoding = bom_encoding(source)
            progress("Import sur disque · détection du schéma…")
            options = dict(
                header=True,
                all_varchar=True,
                sample_size=20480,
                encoding="utf-8",
                strict_mode=True,
                ignore_errors=False,
                parallel=False,
                hive_partitioning=False,
                skiprows=0,
                null_padding=False,
                comment="",
                quotechar='"',
                escapechar='"',
            )
            if delimiter:
                options["delimiter"] = delimiter
            self.streaming_chunks = 0
            self.single_pass_used = False
            try:
                self.check_cancelled()
                self.db.execute("BEGIN")
                if sheet is not None:
                    from fireblade.core.spreadsheets import csv_from_sheet

                    if source.suffix.lower() == ".xls":
                        from fireblade.core.legacy_excel import csv_from_sheet

                    def report_rows(rows, total, estimated):
                        on_sheet_progress("reading", rows=rows, total=total, estimated=estimated)

                    incoming = csv_from_sheet(
                        source,
                        sheet,
                        self.path.parent,
                        self.check_cancelled,
                        on_rows=report_rows if on_sheet_progress else None,
                    )
                else:
                    incoming = self.utf8_input(source, encoding)
                with incoming as input_path, csv_chunks.native_scan_path(input_path) as scan_path:
                    self.check_cancelled()
                    if on_sheet_progress:
                        on_sheet_progress("indexing")
                    options["skiprows"] = csv_chunks.leading_blank_records(
                        input_path, self.check_cancelled
                    )
                    separator = delimiter
                    blank_records = clean_single_column = False
                    headers = None
                    relation = None
                    # Declared before the read: the memory fallback below runs even
                    # when the reader itself failed, before any provenance is built.
                    provenance_columns = [
                        (name, str(provenance[key]))
                        for key, name in (
                            ("artifact", "Fireblade_ArtifactSource"),
                            ("parser", "Fireblade_Parser"),
                        )
                        if provenance and provenance.get(key)
                    ]
                    extra_names = [name for name, _value in provenance_columns]
                    extras = []
                    from fireblade.core import sparse_union

                    compact = None
                    if (
                        provenance
                        and provenance.get("working_path")
                        and delimiter == ","
                        and input_path.stat().st_size
                        <= min(32, self.settings.memory_mb // 4) * 1024**2
                    ):
                        compact = sparse_union.import_wide_reader_table(
                            self, input_path, provenance_columns
                        )
                    if compact is not None:
                        headers = compact
                    elif (needs_validation or input_path != source) and (
                        multiline := csv_chunks.multiline_header(
                            input_path, delimiter, options["skiprows"]
                        )
                    ):
                        separator, header = multiline
                        headers = csv_chunks.fallback_headers(header)
                        self._import_csv_rows(
                            input_path, headers, separator, progress, provenance_columns
                        )
                    else:
                        try:
                            if input_path != source:
                                needs_validation = True
                            if needs_validation:
                                if not separator:
                                    separator = self._csv_separator(scan_path, options["skiprows"])
                                    options["delimiter"] = separator
                                blank_records = self._validate_csv_records(
                                    input_path, separator, progress
                                )
                            try:
                                relation = self.db.read_csv(scan_path, **options)
                            except duckdb.InvalidInputException as exc:
                                # A generated table can hold an entire text line in one
                                # field. Retry the native sniffer only if the whole CSV
                                # fits within the existing per-worker chunk budget.
                                size = input_path.stat().st_size
                                limit = min(
                                    csv_chunks.CHUNK_BYTES, self.settings.memory_mb * 1024**2 // 16
                                )
                                if (
                                    not provenance
                                    or not provenance.get("working_path")
                                    or delimiter != ","
                                    or size > limit
                                    or "\nMaximum line size of " not in str(exc)
                                ):
                                    raise
                                self.db.execute("ROLLBACK")
                                self.check_cancelled()
                                self.db.execute("BEGIN")
                                options["max_line_size"] = size
                                relation = self.db.read_csv(scan_path, **options)
                            headers = relation.columns
                            if not headers:
                                raise ValueError("Aucune colonne dans le CSV")
                            if delimiter is None and len(headers) == 1:
                                self.validate_single_column_header(input_path)
                            if len(headers) == 1:
                                if not separator:
                                    separator = self._csv_separator(scan_path, options["skiprows"])
                                    options["delimiter"] = separator
                                if not needs_validation:
                                    blank_records = self._validate_csv_records(
                                        input_path, separator, progress
                                    )
                                # DuckDB interprets a physically empty line as NULL in
                                # a one-column table. Our other ingestion paths skip it,
                                # keeping only real fields (including quoted empties).
                                clean_single_column = blank_records
                            projections = [
                                f'"{h.replace(chr(34), chr(34) * 2)}" AS "c{i}"'
                                for i, h in enumerate(headers)
                            ]
                            # Provenance used to cost a second Python pass over the whole CSV.
                            # Two constants added by the import give the same columns for free:
                            # the file is read once and never copied.
                            # The events table is addressed by position (c0..cN) and checked
                            # as such, so provenance joins it as two more positions.
                            extras = [
                                "'%s' AS \"c%d\"" % (value.replace("'", "''"), len(headers) + index)
                                for index, (_name, value) in enumerate(provenance_columns)
                            ]
                            progress("Écriture des enregistrements sur disque…")
                            self.check_cancelled()
                            chunk_bytes = min(
                                csv_chunks.CHUNK_BYTES, self.settings.memory_mb * 1024 * 1024 // 16
                            )
                            size = input_path.stat().st_size
                            # A single transaction cannot scale past the budget: DuckDB
                            # keeps uncommitted rows out of the checkpoint, so a 100 GB
                            # export dies whatever the memory. A huge file is committed
                            # chunk by chunk instead, which returns the memory as it goes.
                            if size <= chunk_bytes and not clean_single_column:
                                relation.project(
                                    'row_number() OVER () AS "__row_id", '
                                    + ", ".join(projections + extras)
                                ).create("events")
                            else:
                                # The bound relation already has the dialect and schema.
                                # Only the chunked reader needs a separate separator lookup.
                                imported = not clean_single_column and self._import_single_pass(
                                    lambda: relation, projections + extras, size, progress
                                )
                                relation = None
                                if not imported:
                                    if not separator:
                                        separator = self._csv_separator(
                                            scan_path, options["skiprows"]
                                        )
                                        options["delimiter"] = separator
                                    self._import_chunks(
                                        input_path,
                                        headers,
                                        options,
                                        projections,
                                        separator,
                                        size,
                                        progress,
                                        extras,
                                        extra_names,
                                    )
                        except (duckdb.OutOfMemoryException, MemoryError):
                            # Wide parser exports can exhaust native CSV vectors even
                            # for small files. A merged family of a big collection can have
                            # thousands of columns: the native reader then needs room for them,
                            # and given it (one thread, a budget that follows the width) it reads
                            # the file in seconds where the row-by-row path below needs hours.
                            relation = None
                            self._rollback_import()
                            self.check_cancelled()
                            self.db.execute("BEGIN")
                            wide_done = bool(
                                headers
                                and not clean_single_column
                                and self._import_wide(
                                    scan_path,
                                    input_path.stat().st_size,
                                    headers,
                                    options,
                                    extras,
                                    progress,
                                )
                            )
                            if not wide_done:
                                self.db.execute("ROLLBACK")
                                self.check_cancelled()
                                self.db.execute("BEGIN")
                                if not separator:
                                    try:
                                        separator = self._csv_separator(
                                            scan_path, options["skiprows"]
                                        )
                                    except duckdb.OutOfMemoryException:
                                        self.db.execute("ROLLBACK")
                                        self.check_cancelled()
                                        self.db.execute("BEGIN")
                                        csv.field_size_limit(
                                            max(csv.field_size_limit(), 16 * 1024 * 1024)
                                        )
                                        separator = self._fallback_csv_separator(
                                            input_path, options["skiprows"]
                                        )
                                if not headers:
                                    with input_path.open(encoding="utf-8-sig", newline="") as probe:
                                        headers = next(
                                            (
                                                row
                                                for row in csv.reader(
                                                    probe, delimiter=separator, strict=True
                                                )
                                                if row
                                            ),
                                            None,
                                        )
                                    if not headers:
                                        raise
                                    headers = csv_chunks.fallback_headers(headers)
                                    if delimiter is None and len(headers) == 1:
                                        self.validate_single_column_header(input_path)
                                relation = None
                                self.db.execute("ROLLBACK")
                                self.check_cancelled()
                                self.db.execute("BEGIN")
                                progress("Import à mémoire réduite…")
                                self._import_csv_rows(
                                    input_path,
                                    headers,
                                    separator,
                                    progress,
                                    provenance_columns,
                                )
                # Reader output can already contain our provenance labels. Keep
                # every source field addressable and name only the added fields.
                headers = _provenance_headers(headers, extra_names)
                count = self.db.execute("SELECT count(*) FROM events").fetchone()[0]
                progress("Vérification de l’intégrité de la source…")
                after_sha = digest()
                after = source.stat()
                if sha != after_sha or csv_chunks.file_identity(before) != csv_chunks.file_identity(
                    after
                ):
                    raise ValueError("Le fichier source a changé pendant l’import")
                info = dict(
                    path=str(source),
                    size=before.st_size,
                    sha256=sha,
                    headers=headers,
                    rows=count,
                    encoding=encoding,
                    delimiter=delimiter or "auto",
                    schema_version=1,
                    **direct_times,
                )
                if provenance is not None:
                    info.update(provenance)
                if compact is not None:
                    info["field_storage"] = sparse_union.SOURCE_FIELDS
                if sheet is not None:
                    info.update(format=source.suffix.lower().lstrip("."), sheet=sheet)
                self.db.execute("CREATE TABLE metadata (key VARCHAR PRIMARY KEY, value VARCHAR)")
                self.db.execute("INSERT INTO metadata VALUES ('source', ?)", [json.dumps(info)])
                self.db.execute(
                    "CREATE TABLE bookmarks (row_id BIGINT, column_id INTEGER, note VARCHAR, PRIMARY KEY (row_id, column_id))"
                )
                self.db.execute("CREATE TABLE views (name VARCHAR PRIMARY KEY, value VARCHAR)")
                progress("Validation de l’analyse…")
                with self.finalizing_transaction():
                    self.check_cancelled()
                    self.db.execute("COMMIT")
                    self.db.execute("SET enable_external_access=false")
                self.info, self.headers = info, headers
                self._meridiem_columns.clear()
                return info
            except BaseException:
                self._rollback_import()
                raise

    def huge_threshold(self):
        """Above this, one transaction stops being the right promise."""
        return csv_chunks.transaction_limit(getattr(self.settings, "memory_mb", None))

    def single_pass_limit(self):
        """Above this size the file is read chunk by chunk, not in one pass.

        One transaction holds every row it inserts, so the ceiling is the same one
        that decides when an import starts committing as it goes.
        """
        return self.huge_threshold()

    def _import_single_pass(self, read, projections, size, progress):
        """Create one ordered table when the source fits a single transaction."""
        if size > self.single_pass_limit():
            return False
        self.check_cancelled()
        progress("Écriture des enregistrements sur disque…")
        try:
            read().project('row_number() OVER () AS "__row_id", ' + ", ".join(projections)).create(
                "events"
            )
            self.single_pass_used = True
            return True
        except duckdb.InterruptException as exc:
            raise OperationCancelled() from exc
        except (duckdb.OutOfMemoryException, MemoryError):
            # The reader alone exhausted the budget: the chunked path needs a fresh
            # transaction, since the failed one cannot be reused.
            self.db.execute("ROLLBACK")
            self.check_cancelled()
            self.db.execute("BEGIN")
            return False

    def _import_wide(self, scan_path, size, headers, options, extras, progress):
        """Read a very wide file natively, with the room its columns need.

        DuckDB reads a CSV in vectors of 2048 values per column: at several thousand columns
        that is hundreds of megabytes before a single row is stored, and the ordinary budget
        runs out on a file of a few megabytes. The alternative path inserts row by row and
        takes hours on the same file. Here the budget follows the width (bounded by what the
        machine has), one thread reads, and the previous limits come back afterwards.
        Returns False, leaving the transaction to be restarted, when even that is not enough.
        """
        from fireblade.core.settings import available_memory_mb

        # About a third of a MiB per column held by the reader, plus a margin for the rest.
        wanted = max(self.settings.memory_mb, int((len(headers) + len(extras)) * 0.35) + 512)
        # A container's RAM limit can be much smaller than the physical host.
        ceiling = max(64, int(available_memory_mb() * 0.7))
        # Never more than three times what the analyst configured: the setting stays a budget.
        budget = min(wanted, ceiling, 3 * self.settings.memory_mb)
        if budget <= self.settings.memory_mb and self.settings.effective_threads <= 1:
            return False
        progress("Import sur disque · fichier très large, lecture native…")
        try:
            self.db.execute(f"SET memory_limit='{budget}MB'")
            self.db.execute("SET threads=1")
            names = [f"c{index}" for index in range(len(headers))]
            return self._import_single_pass(
                lambda: self.db.read_csv(scan_path, **dict(options, names=names)),
                [f'"{name}"' for name in names] + list(extras),
                size,
                progress,
            )
        except (duckdb.OutOfMemoryException, MemoryError):
            return False
        finally:
            self.db.execute(f"SET memory_limit='{self.settings.memory_mb}MB'")
            self.db.execute(f"SET threads={self.settings.effective_threads}")

    def _import_chunks(
        self,
        input_path,
        headers,
        options,
        projections,
        separator,
        size,
        progress,
        extras=(),
        extra_names=(),
    ):
        """One temporary chunk at a time, committed as it goes past the threshold."""
        chunk_bytes = min(csv_chunks.CHUNK_BYTES, self.settings.memory_mb * 1024 * 1024 // 16)
        streaming = size > self.huge_threshold()
        self.streaming_chunks = 0
        written = 0
        self.db.execute(
            "CREATE TABLE events (__row_id BIGINT, "
            + ", ".join(f'"c{index}" VARCHAR' for index in range(len(headers) + len(extras)))
            + ")"
        )
        chunks = csv_chunks.csv_chunks(
            input_path, headers, separator, self.path.parent, chunk_bytes, self.check_cancelled
        )
        try:
            for chunk, records in chunks:
                self.check_cancelled()
                batch_options = dict(options, delimiter=",", skiprows=0)
                with csv_chunks.native_scan_path(chunk) as scan_path:
                    batch = self.db.read_csv(scan_path, **batch_options)
                    batch = batch.project(
                        f'row_number() OVER () + {written} AS "__row_id", '
                        + ", ".join(projections + list(extras))
                    )
                    batch.insert_into("events")
                    del batch
                written += records
                if streaming:
                    self.streaming_chunks += 1
                    # Committed rows leave the buffer manager: the memory this import
                    # needs stops growing with the file. Interruption rebuilds it.
                    self.db.execute("COMMIT")
                    self.check_cancelled()
                    self.db.execute("BEGIN")
                progress(f"Import sur disque · {written:,} enregistrements écrits…")
        finally:
            chunks.close()

    def _import_csv_rows(self, source, headers, delimiter, progress, extras=()):
        """Atomic low-memory fallback; preserve original cells and explicit row IDs.

        This is the path that must survive any machine: it is the one a collection
        takes when the native reader cannot fit the file. If even this fails for
        memory, the budget is raised and the import restarted from an empty table,
        so the outcome depends on the data, never on the size of the machine.
        """
        csv.field_size_limit(max(csv.field_size_limit(), 16 * 1024 * 1024))
        self.db.execute(
            "CREATE TABLE events (__row_id BIGINT, "
            + ", ".join(f'"c{i}" VARCHAR' for i in range(len(headers) + len(extras)))
            + ")"
        )
        fields = ",".join(f"record[{index}]" for index in range(1, len(headers) + len(extras) + 1))
        batch_statement = (
            f"INSERT INTO events SELECT row_number() OVER () + ?::BIGINT,{fields} "
            "FROM (SELECT unnest(?::JSON::VARCHAR[][]) AS record)"
        )
        row_statement = (
            "INSERT INTO events VALUES ("
            + ",".join("?" for _ in range(1 + len(headers) + len(extras)))
            + ")"
        )
        batch_limit = 1024 * 1024
        pending, size, written = [], 1, 0
        extra_values = [value for _name, value in extras]

        def insert(statement, parameters, count):
            self.check_cancelled()
            try:
                inserted = self.db.execute(statement, parameters).fetchone()[0]
            except (duckdb.OutOfMemoryException, MemoryError) as exc:
                raise duckdb.OutOfMemoryException(
                    f"Out of Memory Error: insert into events failed at row {written}"
                ) from exc
            if inserted != count:
                raise ValueError("The CSV batch did not retain every record.")

        def flush():
            nonlocal size
            insert(
                batch_statement,
                [written - len(pending), "[" + ",".join(pending) + "]"],
                len(pending),
            )
            pending.clear()
            size = 1

        with source.open(encoding="utf-8-sig", newline="") as incoming:
            if not delimiter:
                sample = incoming.read(65536)
                incoming.seek(0)
                delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
            reader = csv.reader(incoming, delimiter=delimiter, strict=True)
            next((row for row in reader if row), None)
            for row in reader:
                self.check_cancelled()
                if not row:
                    continue
                if len(row) != len(headers):
                    raise ValueError(f"CSV incohérent à la ligne {reader.line_num}")
                # DuckDB's default null string is the empty CSV field, quoted or not.
                values = [value or None for value in row] + extra_values
                record, record_size = None, batch_limit
                if sum(len(value) for value in values if value is not None) < batch_limit:
                    record = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
                    record_size = len(record.encode("utf-8")) + 1
                if pending and (len(pending) == 64 or size + record_size > batch_limit):
                    flush()
                    progress(f"Import sur disque · {written:,} enregistrements écrits…")
                written += 1
                # Large records would otherwise require a second, possibly
                # much larger, copy while DuckDB decodes the JSON.
                if record is None or record_size >= batch_limit:
                    insert(row_statement, [written, *values], 1)
                else:
                    pending.append(record)
                    size += record_size
            if pending:
                flush()

    def add_derived_columns(self, definitions):
        """Add declarative columns atomically; source metadata/bytes stay intact."""
        from fireblade.core.derived import compile_definition

        definitions = list(definitions)
        with self.operation(final_check=False):
            if not self.headers:
                raise ValueError("Importez une source avant de calculer des colonnes")
            if not definitions or len(self.derived) + len(definitions) > 64:
                raise ValueError("De 1 à 64 colonnes dérivées par analyse")
            planned = self.derived + definitions
            headers = self.headers[: len(self.info["headers"])]
            sql = 'SELECT * FROM "__fireblade_source_events"'
            for definition in planned:
                name = definition.get("name") if isinstance(definition, dict) else None
                if not isinstance(name, str) or name.casefold() in {h.casefold() for h in headers}:
                    raise ValueError("Nom de colonne dérivée absent ou déjà utilisé")

                def column(index):
                    if index in (-1, -2, -3):
                        return self.expression_column(index)
                    if type(index) is not int or not 0 <= index < len(headers):
                        raise ValueError(
                            "Une colonne dérivée ne peut référencer que les colonnes précédentes"
                        )
                    return self._storage_column(index)

                column.case = self
                expression = compile_definition(
                    definition, headers, column, self.numeric_expression
                )
                sql = f'SELECT events.*, cast(({expression}) AS VARCHAR) AS "c{len(headers)}" FROM ({sql}) AS events'
                headers.append(name)
            try:
                self.db.execute("BEGIN")
                if not self.derived and not self.info.get("columnar_shapes"):
                    # DuckDB blocks renaming a table with dependent indexes.
                    # Rebuild our optional navigation index on its new storage
                    # name, only when a point page is subsequently requested.
                    self.db.execute('DROP INDEX IF EXISTS "__fireblade_source_id"')
                    self.db.execute('ALTER TABLE events RENAME TO "__fireblade_source_events"')
                else:
                    self.db.execute("DROP VIEW events")
                self.db.execute("CREATE VIEW events AS " + sql)
                # Bind the entire plan before committing, without scanning the file.
                self.db.execute("SELECT * FROM events LIMIT 0")
                # A name the engine only meets when it evaluates a row (a time zone that does not
                # exist) must be refused now, not leave an analysis that fails on every page.
                try:
                    self.db.execute("SELECT * FROM events LIMIT 1").fetchall()
                except duckdb.Error as exc:
                    unknown = re.search(r"Unknown TimeZone '([^']*)'", str(exc))
                    if unknown:
                        raise ValueError(f"Fuseau horaire inconnu : {unknown.group(1)}") from exc
                    first = (str(exc).splitlines() or [""])[0][:200]
                    raise ValueError(f"Colonne dérivée impossible à calculer : {first}") from exc
                self.db.execute(
                    "INSERT OR REPLACE INTO metadata VALUES ('derived', ?)", [json.dumps(planned)]
                )
                with self.finalizing_transaction():
                    self.check_cancelled()
                    self.db.execute("COMMIT")
            except BaseException:
                with self.finalizing_transaction():
                    self.db.execute("ROLLBACK")
                raise
            self.headers, self.derived = headers, planned
            self._meridiem_columns.clear()
            self._page_cache_key = self._outline_key = None
            self._source_index_tried = False
        return headers

    def derived_quality(self, columns=None):
        """Report missing/invalid derived values; never discard their rows."""
        columns = (
            list(range(len(self.info["headers"]), len(self.headers)))
            if columns is None
            else columns
        )
        with self.operation():
            return {
                self.headers[i]: self.db.execute(
                    f"SELECT count(*) FILTER (WHERE {self.column(i)} IS NULL),count(*) FROM events"
                ).fetchone()
                for i in columns
            }

    def where(self, view: View, path=()):
        clauses, args = [], []
        if view.search and self.sparse:
            from fireblade.core.sparse_union import values_sql

            clauses.append(
                f"list_contains(list_transform({values_sql(self)}, value -> contains(lower(coalesce(value, '')), lower(?))), true)"
            )
            args.append(view.search)
        elif view.search:
            clauses.append(
                "("
                + " OR ".join(
                    f"contains(lower(coalesce({self.column(i)}, '')), lower(?))"
                    for i in range(len(self.headers))
                )
                + ")"
            )
            args += [view.search] * len(self.headers)
        if view.filters:
            sql, values = self.condition(FilterGroup("and", view.filters))
            clauses.append("(" + sql + ")")
            args.extend(values)
        if view.expression is not None:
            sql, values = self.condition(view.expression)
            clauses.append("(" + sql + ")")
            args.extend(values)
        if len(path) > len(view.groups):
            raise ValueError("Chemin de groupe plus profond que les regroupements de la vue")
        for i, val in enumerate(path):
            clauses.append(f"{group_expression(self, view, view.groups[i])} IS NOT DISTINCT FROM ?")
            args.append(val)
        if view.bookmarks_only:
            clauses.append("__row_id IN (SELECT row_id FROM bookmarks WHERE column_id=?)")
            args.append(self.ROW_NOTE)
        return (" WHERE " + " AND ".join(clauses) if clauses else ""), args

    def expression_column(self, index):
        if index == -1:
            return "cast(events.__row_id AS VARCHAR)"
        if index == -2:
            return (
                "cast(EXISTS(SELECT 1 FROM bookmarks b WHERE b.row_id=events.__row_id "
                f"AND b.column_id={self.ROW_NOTE}) AS VARCHAR)"
            )
        if index == -3:
            return (
                "(SELECT b.note FROM bookmarks b WHERE b.row_id=events.__row_id AND b.column_id=-1)"
            )
        return self.column(index)

    def condition(self, expression):
        return compile_condition(expression, self.expression_column, self.numeric_expression)

    def total_summary(self, view):
        """One filtered aggregate over source rows, independent of grouping/pages."""
        expressions = summary_expressions(self, view, view.total_summaries)
        where, args = self.where(view)
        with self.operation():
            return self.db.execute(
                "SELECT count(*)"
                + "".join(", " + value for value in expressions)
                + " FROM events"
                + where,
                args,
            ).fetchone()

    def validate_view(self, view):
        self.where(view)
        self.order(view)
        if not isinstance(view.tle_fields, dict) or len(view.tle_fields) > len(self.headers):
            raise ValueError("Correspondances TLE invalides")
        for key, value in view.tle_fields.items():
            if (
                not isinstance(key, str)
                or not key.isdecimal()
                or not 0 <= int(key) < len(self.headers)
                or not isinstance(value, dict)
                or set(value) != {"name", "field"}
                or any(not isinstance(v, str) or not 1 <= len(v) <= 1000 for v in value.values())
            ):
                raise ValueError("Correspondance de colonne TLE invalide")
        import re

        if (
            not isinstance(view.tle_expressions, dict)
            or len(view.tle_expressions) > 64
            or any(
                not isinstance(key, str)
                or not re.fullmatch(r"[0-9a-f]{64}", key)
                or not isinstance(value, str)
                or len(value) > 65536
                for key, value in view.tle_expressions.items()
            )
        ):
            raise ValueError("Expressions TLE d’origine invalides")
        if type(view.auto_row_height) is not bool or any(
            type(value) is not int or not 0 <= value <= 10000
            for value in (view.row_height, view.group_row_height, view.header_height)
        ):
            raise ValueError("Hauteur de ligne ou d’en-tête invalide")
        if (
            view.group_footer_mode not in ("hidden", "expanded", "always")
            or type(view.show_total_footer) is not bool
        ):
            raise ValueError("Affichage des pieds de page invalide")
        summary_expressions(self, view, view.total_summaries)
        if type(view.expand_all) is not bool:
            raise ValueError("expand_all doit être un booléen")
        if len(view.groups) != len(set(view.groups)):
            raise ValueError("Une colonne ne peut apparaître deux fois dans les groupes")
        for column in view.groups:
            group_expression(self, view, column)
        from fireblade.core.summaries import group_sort_terms

        group_sort_terms(view)
        for key in view.group_sorts:
            self.column(key.column)
        from fireblade.core.tle_appearance import validate_styles

        validate_styles(view.layout_styles, len(self.headers))
        if type(view.global_rules_enabled) is not bool:
            raise ValueError("L’activation des règles globales doit être un booléen")
        validate_format_rules(view.format_rules, self.expression_column, self.numeric_expression)
        summary_expressions(self, view)
        group_order(self, view, self.column(0))
        for mapping in (
            view.pinned_columns,
            view.right_pinned_columns,
            view.boolean_columns,
            view.timestamp_columns,
        ):
            if not isinstance(mapping, list) or len(mapping) != len(set(mapping)):
                raise ValueError("Liste de colonnes invalide")
            for column in mapping:
                self.column(column)
        if set(view.pinned_columns) & set(view.right_pinned_columns):
            raise ValueError("Une colonne ne peut être épinglée des deux côtés")
        if not isinstance(view.pinned_widths, dict) or any(
            not isinstance(key, str)
            or not key.isdecimal()
            or not 0 <= int(key) <= len(self.headers)
            or type(width) is not int
            or not 1 <= width <= 1048575
            for key, width in view.pinned_widths.items()
        ):
            raise ValueError("Largeurs de colonnes épinglées invalides")
        for column in view.group_intervals:
            if not isinstance(column, str) or not column.isdecimal():
                raise ValueError("Intervalle de groupement invalide")
            group_expression(self, view, int(column))

    def page_styles(self, view, rows, global_rules=()):
        """Evaluate conditions on already loaded values, without rescanning events."""
        if not view.global_rules_enabled:
            global_rules = ()
        if len(view.format_rules) > 32 or len(global_rules) > 32:
            raise ValueError("32 règles locales et 32 règles globales au maximum")
        rules = list(view.format_rules) + list(global_rules)
        if not rows or not rules:
            return {}
        projections, args, required = [], [], set()

        def collect_columns(condition):
            if isinstance(condition, Filter):
                if condition.operator == "expression":
                    from fireblade.core.expressions import referenced_columns

                    required.update(
                        referenced_columns(condition.value, self.headers, self.expression_functions)
                    )
                else:
                    required.add(condition.column)
            else:
                for child in condition.children:
                    collect_columns(child)

        for rule in rules:
            if rule.target is not None:
                self.column(rule.target)
            sql, values = self.condition(rule.condition) if rule.enabled else ("FALSE", [])
            if rule.enabled:
                collect_columns(rule.condition)
            projections.append("(" + sql + ")")
            args.extend(values)
        from fireblade.core.statistical_rules import matches as statistical_matches
        from fireblade.core.statistical_rules import source_column

        stat_columns = sorted(
            {
                source_column(r)
                for r in rules
                if r.enabled and r.statistic and r.statistic not in ("unique", "duplicate")
            }
        )
        required.update(stat_columns)
        for column in stat_columns:
            projections.append(self.numeric_expression(self.column(column)))
        columns = sorted(i for i in required if i >= 0)
        # The page contains logical values, not necessarily physical columns.
        # For sparse analyses, reconstitute just the requested map entries so
        # the normal condition compiler and statistical projections still work.
        aliases = ["__row_id"] + [f'"c{i}"' for i in columns]
        visible = "visible"
        if self.sparse:
            from fireblade.core.sparse_union import FIELD_COLUMN, PREFIX

            mapped = [i for i in columns if PREFIX <= i < len(self.info["headers"])]
            if mapped:
                keys = ",".join(str(i) for i in mapped)
                fields = ",".join(f'"c{i}"' for i in mapped)
                name = FIELD_COLUMN
                extras = ""
                if self.info.get("columnar_fields"):
                    from fireblade.core.columnar_union import COLD, native_column

                    name = COLD
                    extras = "".join(
                        f', "c{i}" AS "{native_column(i)}"'
                        for i in mapped
                        if i in self.info["columnar_fields"]
                    )
                visible = f'(SELECT *, map([{keys}], [{fields}]) AS "{name}"{extras} FROM visible)'
        record = "(cast(? AS BIGINT)" + ", cast(? AS VARCHAR)" * len(columns) + ")"
        values = [value for row in rows for value in [row[0]] + [row[i + 1] for i in columns]]
        with self.operation():
            result = self.db.execute(
                "WITH visible("
                + ",".join(aliases)
                + ") AS (VALUES "
                + ",".join(record for _ in rows)
                + ") "
                "SELECT __row_id, " + ", ".join(projections) + f" FROM {visible} AS events",
                values + args,
            ).fetchall()
        numbers = {
            (row[0], column): row[1 + len(rules) + i]
            for row in result
            for i, column in enumerate(stat_columns)
        }
        stats = statistical_matches(self, view, rules, rows, numbers)
        return {
            row[0]: tuple(
                i
                for i, matched in enumerate(row[1 : 1 + len(rules)])
                if matched and (i not in stats or row[0] in stats[i])
            )
            for row in result
        }

    @staticmethod
    def numeric_expression(column):
        # The general DECIMAL parser is expensive for 128-bit decimals. Integer
        # strings can take the much faster HUGEINT parser without using floats.
        # Decimal / scientific / invalid strings keep DuckDB's original semantics.
        return (
            f"CASE WHEN regexp_full_match({column}, '[[:space:]]*[+-]?[0-9]+[[:space:]]*') "
            f"THEN try_cast(try_cast({column} AS HUGEINT) AS DECIMAL(38,10)) "
            f"ELSE try_cast({column} AS DECIMAL(38,10)) END"
        )

    def has_meridiem(self, index):
        from fireblade.core.timestamps import has_meridiem_sql

        with self.operation():
            if index not in self._meridiem_columns:
                match = has_meridiem_sql(self.column(index))
                self._meridiem_columns[index] = (
                    self.db.execute(f"SELECT 1 FROM events WHERE {match} LIMIT 1").fetchone()
                    is not None
                )
            return self._meridiem_columns[index]

    def order(self, view):
        keys = view.sorts or (
            [SortKey(view.sort_column, view.sort_type, view.descending)]
            if view.sort_column is not None
            else []
        )
        if len(keys) > 16 or len({key.column for key in keys}) != len(keys):
            raise ValueError("16 colonnes de tri distinctes au maximum")
        parts = []
        for key in keys:
            col = self.column(key.column)
            if key.kind not in ("text", "number", "timestamp"):
                raise ValueError("Type de tri invalide")
            if key.kind == "number":
                col = self.numeric_expression(col)
            elif key.kind == "timestamp":
                from fireblade.core.timestamps import timestamp_order_key

                col = timestamp_order_key(col)
            parts.append(f"{col} {'DESC' if key.descending else 'ASC'} NULLS LAST")
        return " ORDER BY " + ", ".join(parts + ["__row_id"])

    def page(self, view: View, path=(), offset=0, limit=None):
        limit = self.settings.page_size if limit is None else limit
        with self.operation():
            where, args = self.where(view, path)
            limit, offset = max(1, min(limit, self.settings.page_size)), max(0, offset)
            if len(path) < len(view.groups):
                col = group_expression(self, view, view.groups[len(path)])
                summaries = summary_expressions(self, view)
                extra = ", " + ", ".join(summaries) if summaries else ""
                sql = f"SELECT {col}, count(*){extra} FROM events{where} GROUP BY {col} ORDER BY {group_order(self, view, col, group_column=view.groups[len(path)])} LIMIT ? OFFSET ?"
            else:
                order = self.order(view)
                key = (where, tuple(args), order, self._bookmark_revision)
                if (
                    self.settings.cache_sorted_pages
                    and not getattr(self, "_wide_pages", False)
                    and (offset >= self.settings.max_loaded_rows or self._page_cache_key == key)
                ):
                    return self.sorted_page(where, args, order, key, offset, limit)
                from fireblade.core.sparse_union import record_columns

                sql = f"SELECT {record_columns(self)} FROM events{where}{order} LIMIT ? OFFSET ?"
                if self.sparse:
                    from fireblade.core.sparse_union import expand_record

                    return [
                        expand_record(self, row)
                        for row in self.db.execute(sql, args + [limit, offset]).fetchall()
                    ]
            if len(path) >= len(view.groups) and getattr(self, "_wide_pages", False):
                return self._page_columns(view, where, args, offset, limit)
            try:
                return self.db.execute(sql, args + [limit, offset]).fetchall()
            except duckdb.OutOfMemoryException:
                if len(path) < len(view.groups):
                    raise
                self._wide_pages = True
                return self._page_columns(view, where, args, offset, limit)

    def _page_columns(self, view, where, args, offset, limit):
        """Read a wide page in column batches without raising the DB memory budget."""
        ids = [
            row[0]
            for row in self.db.execute(
                "SELECT __row_id FROM events" + where + self.order(view) + " LIMIT ? OFFSET ?",
                args + [limit, offset],
            ).fetchall()
        ]
        if not ids:
            return []
        rows = self._rows_columns(ids)
        return [tuple(rows[row_id]) for row_id in ids]

    def _rows_columns(self, ids):
        """Point reads of very wide ordinary analyses, within the engine budget."""
        rows = {row_id: [row_id] + [None] * len(self.headers) for row_id in ids}
        found = set()
        placeholders = ",".join("?" for _ in ids)
        for start in range(0, len(self.headers), 32):
            self.check_cancelled()
            end = min(start + 32, len(self.headers))
            columns = ",".join(self.column(i) for i in range(start, end))
            for record in self.db.execute(
                f"SELECT __row_id,{columns} FROM events WHERE __row_id IN ({placeholders})", ids
            ).fetchall():
                found.add(record[0])
                rows[record[0]][start + 1 : end + 1] = record[1:]
        return {row_id: rows[row_id] for row_id in found}

    def outline_page(self, view, offset=0, limit=None, progress=lambda _: None):
        from fireblade.core.outline import outline_page

        return outline_page(self, view, offset, limit, progress)

    def rows_by_ids(self, ids):
        """Bounded point acquisition. Caller holds operation()/the query lock."""
        ids = list(ids)
        if not ids:
            return {}
        if len(ids) > self.settings.page_size or any(type(i) is not int for i in ids):
            raise ValueError("Page d’identifiants invalide")
        # The native on-disk ID index avoids rescanning wide evidence payloads
        # for every deep page. It is optional and skipped for tiny budgets or a
        # read-only analysis; failed allocation falls back to a regular scan.
        if (
            not self._source_index_tried
            and self.settings.cache_sorted_pages
            and self.settings.memory_mb >= 128
            and not self._read_only
        ):
            self._source_index_tried = True
            table = "__fireblade_source_events" if self.derived else "events"
            if self.info.get("columnar_shapes"):
                from fireblade.core.columnar_union import BASE

                table = BASE
            try:
                with self.serial_query_threads():
                    self.db.execute(
                        f'CREATE INDEX IF NOT EXISTS "__fireblade_source_id" ON "{table}"(__row_id)'
                    )
            except duckdb.OutOfMemoryException:
                pass
        from fireblade.core.sparse_union import record_columns

        query = (
            f"SELECT {record_columns(self)} FROM events WHERE __row_id IN ("
            + ",".join("?" for _ in ids)
            + ")"
        )
        try:
            rows = self.db.execute(query, ids).fetchall()
        except duckdb.OutOfMemoryException:
            if self.sparse:
                raise
            return {row_id: tuple(row) for row_id, row in self._rows_columns(ids).items()}
        if self.sparse:
            from fireblade.core.sparse_union import expand_record

            rows = [expand_record(self, row) for row in rows]
        return {row[0]: row for row in rows}

    def sorted_page(self, where, args, order, key, offset, limit):
        """One temporary order at a time, containing IDs rather than full rows.

        The first window uses Top-N. Navigating beyond it builds a reusable order
        inside DuckDB's buffer/spill budget, removed when the connection closes.
        """
        if key != self._page_cache_key:
            self._page_cache_key = None
            self.db.execute(
                'CREATE OR REPLACE TEMP TABLE "__timeline_order" AS '
                f"SELECT row_number() OVER ({order}) AS position, __row_id FROM events{where}",
                args,
            )
            self.check_cancelled()
            self._page_cache_key = key
        ids = [
            row[0]
            for row in self.db.execute(
                'SELECT __row_id FROM "__timeline_order" WHERE position>? AND position<=? ORDER BY position',
                [offset, offset + limit],
            ).fetchall()
        ]
        records = self.rows_by_ids(ids)
        return [records[i] for i in ids]

    def count(self, view):
        with self.operation():
            where, args = self.where(view)
            return self.db.execute("SELECT count(*) FROM events" + where, args).fetchone()[0]

    ROW_NOTE = -1  # column_id of a note that belongs to the whole row

    def migrate_bookmarks(self):
        """Give an analysis written before cell notes a column_id to write into."""
        columns = [
            row[0]
            for row in self.db.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name='bookmarks'"
            ).fetchall()
        ]
        if self._read_only:
            if columns and "column_id" not in columns:
                # Keep the original analysis untouched. All existing annotation
                # consumers see the modern row-note schema on this connection.
                database = self.db.execute("SELECT current_database()").fetchone()[0]
                quoted = '"' + database.replace('"', '""') + '"'
                self.db.execute(
                    "CREATE TEMP VIEW bookmarks AS SELECT row_id, "
                    f"{self.ROW_NOTE}::INTEGER AS column_id, note FROM {quoted}.main.bookmarks"
                )
            return
        if not columns:
            self.db.execute(
                "CREATE TABLE bookmarks (row_id BIGINT, column_id INTEGER, note VARCHAR, "
                "PRIMARY KEY (row_id, column_id))"
            )
            return
        if "column_id" in columns:
            return
        with self.operation():
            self.db.execute("BEGIN")
            try:
                self.db.execute(
                    "CREATE TABLE bookmarks_cell (row_id BIGINT, column_id INTEGER, note VARCHAR, "
                    "PRIMARY KEY (row_id, column_id))"
                )
                self.db.execute(
                    f"INSERT INTO bookmarks_cell SELECT row_id, {self.ROW_NOTE}, note FROM bookmarks"
                )
                self.db.execute("DROP TABLE bookmarks")
                self.db.execute("ALTER TABLE bookmarks_cell RENAME TO bookmarks")
                self.db.execute("COMMIT")
            except BaseException:
                try:
                    self.db.execute("ROLLBACK")
                except duckdb.TransactionException:
                    pass
                raise

    def bookmark(self, row_id, note, column=None):
        """A note on one cell, or on the whole row when `column` is None."""
        if column is None:
            return self.bookmark_many([row_id], note, "remove" if note is None else "replace")
        self.set_cell_note(row_id, column, note)

    def set_cell_note(self, row_id, column, note):
        """Store the note of one cell; `None` removes it."""
        if type(row_id) is not int or not 1 <= row_id <= self.info.get("rows", 0):
            raise ValueError("Identifiant d’enregistrement invalide")
        if type(column) is not int or not 0 <= column < len(self.headers):
            raise ValueError("Identifiant de colonne invalide")
        if note is not None and not isinstance(note, str):
            raise ValueError("La note doit être du texte")
        with self.operation(final_check=False):
            self.db.execute("BEGIN")
            try:
                if note is None:
                    self.db.execute(
                        "DELETE FROM bookmarks WHERE row_id=? AND column_id=?", [row_id, column]
                    )
                else:
                    self.db.execute(
                        "INSERT INTO bookmarks (row_id, column_id, note) VALUES (?, ?, ?) "
                        "ON CONFLICT (row_id, column_id) DO UPDATE SET note=excluded.note",
                        [row_id, column, note],
                    )
                with self.finalizing_transaction():
                    self.check_cancelled()
                    self.db.execute("COMMIT")
                self._bookmark_revision += 1
                return 1
            except BaseException:
                with self.finalizing_transaction():
                    try:
                        self.db.execute("ROLLBACK")
                    except duckdb.TransactionException:
                        pass
                raise

    def cell_notes(self, row_ids=None):
        """{(row_id, column): note} for the notes attached to single cells."""
        if row_ids is not None and not row_ids:
            return {}
        with self.operation():
            sql = "SELECT row_id, column_id, note FROM bookmarks WHERE column_id <> ?"
            args = [self.ROW_NOTE]
            if row_ids is not None:
                sql += " AND row_id IN (SELECT unnest(?::BIGINT[]))"
                args.append(list(row_ids))
            # Parallel DuckDB scans must not determine the presentation order.
            sql += " ORDER BY row_id, column_id"
            return {
                (row_id, column): note
                for row_id, column, note in self.db.execute(sql, args).fetchall()
            }

    def bookmark_many(self, row_ids, note="", mode="mark"):
        """One transaction for an explicit selection, never all rows in a group."""
        if mode not in ("mark", "append", "replace", "remove"):
            raise ValueError("Action de signet inconnue")
        ids, seen = [], set()
        for row_id in row_ids:
            if type(row_id) is not int or not 1 <= row_id <= self.info.get("rows", 0):
                raise ValueError("Identifiant d’enregistrement invalide")
            if row_id not in seen:
                ids.append(row_id)
                seen.add(row_id)
                if len(ids) > 100_000:
                    raise ValueError("Sélection limitée à 100000 enregistrements par opération")
        if mode != "remove" and not isinstance(note, str):
            raise ValueError("La note doit être du texte")
        if not ids:
            return 0
        with self.operation(final_check=False):
            try:
                self.db.execute("BEGIN")
                if mode == "remove":
                    # Only the note of the whole row: a cell note is a different record.
                    self.db.execute(
                        "DELETE FROM bookmarks WHERE column_id=? AND row_id IN (SELECT unnest(?::BIGINT[]))",
                        [self.ROW_NOTE, ids],
                    )
                else:
                    conflict = {
                        "mark": "DO NOTHING",
                        "replace": "DO UPDATE SET note=excluded.note",
                        "append": "DO UPDATE SET note=CASE WHEN bookmarks.note='' THEN excluded.note WHEN excluded.note='' THEN bookmarks.note ELSE bookmarks.note || chr(10) || excluded.note END",
                    }[mode]
                    self.db.execute(
                        "INSERT INTO bookmarks (row_id, column_id, note) "
                        "SELECT row_id, ?, ? FROM unnest(?::BIGINT[]) AS chosen(row_id) "
                        "ON CONFLICT (row_id, column_id) " + conflict,
                        [self.ROW_NOTE, "" if mode == "mark" else note, ids],
                    )
                with self.finalizing_transaction():
                    self.check_cancelled()
                    self.db.execute("COMMIT")
                self._bookmark_revision += 1
                return len(ids)
            except BaseException:
                with self.finalizing_transaction():
                    try:
                        self.db.execute("ROLLBACK")
                    except duckdb.TransactionException:
                        pass
                raise

    def bookmarks(self, row_ids=None):
        if row_ids is not None and not row_ids:
            return {}
        with self.operation():
            sql = "SELECT row_id, note FROM bookmarks WHERE column_id = ?"
            args = [self.ROW_NOTE]
            if row_ids is not None:
                sql += " AND row_id IN (SELECT unnest(?::BIGINT[]))"
                args.append(list(row_ids))
            sql += " ORDER BY row_id"
            return dict(self.db.execute(sql, args).fetchall())

    def bookmark_count(self):
        """Count row bookmarks without loading their notes or counting cell annotations."""
        with self.operation():
            return self.db.execute(
                "SELECT count(*) FROM bookmarks WHERE column_id = ?", [self.ROW_NOTE]
            ).fetchone()[0]

    def view(self, name):
        with self.operation():
            row = self.db.execute("SELECT value FROM views WHERE name = ?", [name]).fetchone()
            return View.from_json(row[0]) if row else None

    def save_view(self, name, view):
        with self.operation(final_check=False):
            self.db.execute("INSERT OR REPLACE INTO views VALUES (?, ?)", [name, view.to_json()])

    def views(self):
        with self.operation():
            return {
                name: View.from_json(value)
                for name, value in self.db.execute("SELECT * FROM views ORDER BY name").fetchall()
            }

    def export(self, target, view, grouped=False, include_annotations=False, columns=None):
        target = Path(target).resolve()
        from fireblade.core.paths import protected_destination

        if protected_destination(target, (self.path, self.info["path"])):
            raise ValueError("L’export ne peut pas écraser la source ou le dossier d’analyse")
        # Atomic replacement: failed exports never leave an apparently complete CSV.
        temporary = target.with_name(target.name + ".partial")
        if temporary.exists():
            raise ValueError(f"Le fichier temporaire existe déjà : {temporary}")
        with self.operation(final_check=False), self.serial_query_threads():
            where, args = self.where(view)
            selected = list(range(len(self.headers))) if columns is None else list(columns)
            if not selected or len(selected) != len(set(selected)):
                raise ValueError("Choisissez au moins une colonne distincte à exporter")
            cols = ", ".join(self.column(i) for i in selected)
            headers = [self.headers[i] for i in selected]
            if grouped and include_annotations:
                raise ValueError(
                    "Les notes s’exportent par enregistrement, pas par comptage de groupes"
                )
            if grouped and view.groups:
                expressions = [group_expression(self, view, i) for i in view.groups]
                cols = ", ".join(expressions)
                ties = ", ".join(col + " ASC NULLS LAST" for col in expressions)
                summaries = summary_expressions(self, view)
                extra = ", " + ", ".join(summaries) if summaries else ""
                primary = group_order(self, view, expressions[0], include_tie=False)
                sql = f"SELECT {cols}, count(*){extra} FROM events{where} GROUP BY {cols} ORDER BY {primary}, {ties}"
                if view.group_sorts or len(view.groups) > 1:
                    from fireblade.core.summaries import grouped_export_query

                    sql, args = grouped_export_query(self, view, where, args)
                headers = (
                    [
                        "Row tags"
                        if i == TAG_GROUP_COLUMN
                        else "Bookmark status"
                        if i == BOOKMARK_GROUP_COLUMN
                        else self.headers[i]
                        for i in view.groups
                    ]
                    + ["Count"]
                    + [f"{s.operation}({self.headers[s.column]})" for s in view.summaries]
                )
            else:
                annotations = ""
                if include_annotations:
                    # Row-level notes only: a row can now carry several cell notes.
                    annotations = (
                        ", __row_id, EXISTS(SELECT 1 FROM bookmarks b WHERE b.row_id=events.__row_id AND b.column_id=-1), "
                        "(SELECT b.note FROM bookmarks b WHERE b.row_id=events.__row_id AND b.column_id=-1)"
                    )
                    cols += annotations
                    headers = headers.copy()
                    existing = {h.casefold() for h in headers}
                    for name in (
                        "Fireblade_SourceRecord",
                        "Fireblade_Bookmarked",
                        "Fireblade_Note",
                    ):
                        candidate, number = name, 2
                        while candidate.casefold() in existing:
                            candidate = f"{name}_{number}"
                            number += 1
                        headers.append(candidate)
                        existing.add(candidate.casefold())
                sql = f"SELECT {cols} FROM events{where}{self.order(view)}"
                if self.sparse:
                    from fireblade.core.sparse_union import record_columns

                    cols = record_columns(self, "events.*") + annotations
                    sql = f"SELECT {cols} FROM events{where}{self.order(view)}"
            owns_temporary = False
            try:
                expected = self.db.execute(
                    "SELECT count(*) FROM (" + sql + ") AS export_coverage", args
                ).fetchone()[0]
                if view.bookmarks_only and not expected:
                    held = self.db.execute(
                        "SELECT count(*) FROM bookmarks WHERE column_id=?", [self.ROW_NOTE]
                    ).fetchone()[0]
                    if held:
                        raise ValueError(
                            f"Nothing to export: no annotated row matches the current view, while this analysis holds {held} annotation(s). Clear the filters to export them."
                        )
                    raise ValueError("Nothing to export: this analysis holds no annotation yet.")
                from fireblade.core.coverage import ExportCursor, verify_export

                try:
                    native_cursor = self.db.execute(sql, args)
                except duckdb.OutOfMemoryException:
                    if grouped or view.sorts or view.sort_column is not None:
                        raise
                    from fireblade.core.export_rows import SourceOrderCursor

                    native_cursor = SourceOrderCursor(self, cols, where, args)
                if self.sparse and not (grouped and view.groups):
                    from fireblade.core.sparse_union import ExportCursor as SparseExportCursor

                    native_cursor = SparseExportCursor(self, native_cursor, selected)
                cursor = ExportCursor(native_cursor)
                if target.suffix.lower() == ".xlsx":
                    from fireblade.core.spreadsheets import write_xlsx

                    with temporary.open("xb"):
                        owns_temporary = True
                    write_xlsx(
                        temporary,
                        headers,
                        cursor,
                        self.settings.export_batch_rows,
                        self.check_cancelled,
                    )
                else:
                    with temporary.open("x", encoding="utf-8-sig", newline="") as out:
                        owns_temporary = True
                        writer = csv.writer(out)
                        writer.writerow(headers)
                        while batch := cursor.fetchmany(self.settings.export_batch_rows):
                            self.check_cancelled()
                            writer.writerows(batch)
                self.check_cancelled()
                if cursor.written != expected:
                    raise ValueError(
                        f"Export incomplet : {cursor.written} lignes écrites sur {expected} attendues"
                    )
                verified = verify_export(
                    temporary,
                    expected,
                    headers,
                    cursor.rows.hexdigest(),
                    xlsx=target.suffix.lower() == ".xlsx",
                    checker=self.check_cancelled,
                )
                sha = verified["sha256"]
                self.check_cancelled()
                os.replace(temporary, target)
                return dict(
                    path=str(target),
                    expected=expected,
                    written=cursor.written,
                    sha256=sha,
                    content_sha256=verified["content_sha256"],
                    verified_rows=verified["verified_rows"],
                    analysis=str(self.path),
                    source=self.info["path"],
                    source_rows=self.info["rows"],
                    available_columns=len(self.headers),
                    view=json.loads(view.to_json()),
                    columns=headers,
                    grouped=bool(grouped and view.groups),
                )
            except BaseException:
                if owns_temporary:
                    temporary.unlink(missing_ok=True)
                raise
