"""Case-local client report drafts and exports of saved revisions."""

import json
import re
from bisect import bisect_left, bisect_right
from contextlib import contextmanager, nullcontext
from datetime import datetime
from html import escape
from io import StringIO
from itertools import accumulate
from threading import RLock
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import HTTPException, Request
from lxml import etree, html
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from fireblade.core.case_workspace import _text
from fireblade.core.client_report import MAX_BYTES
from fireblade.core.investigations import now
from fireblade.core.layout import write_json
from fireblade.web import writer_import
from fireblade.web.client_documents import STYLE
from fireblade.web.report_redaction import compile_rules
from fireblade.web.service import ServiceError, _english

DIRECTORY = "report-drafts"
MAX_DRAFT_FILE = 2 * MAX_BYTES + 32 * 1024
IDENTIFIER = re.compile(r"[0-9a-f]{32}")
SUMMARY = ("id", "title", "language", "revision", "updated")
COUNTS = ("findings", "analyses", "actions", "indicators")
SCOPE_COUNTS = {
    "confirmed",
    "open_excluded",
    "false_positive_excluded",
    "unsourced_excluded",
    "duplicate_excluded",
    "detector_only_excluded",
    "observations_omitted",
    "actions_included",
    "actions_excluded",
    "recommendations",
    "indicators_included",
    "indicators_excluded",
    "hypotheses_included",
    "hypotheses_excluded",
    "inventory_count",
    "analyses",
    "archives",
}
SCOPE_REASONS = {
    "observations",
    "detectors",
    "hypotheses",
    "actions",
    "indicators",
    "inventory",
    "impact",
}
HEADINGS = {f"h{level}" for level in range(1, 7)}
ELEMENTS = HEADINGS | set(
    "a b blockquote br caption code col colgroup dd del div dl dt em font hr i li ol p pre s "
    "section small span strike strong sub sup table tbody td tfoot th thead tr u ul".split()
)
DISCARD = set(
    "applet audio button canvas embed form frame frameset iframe img input link math meta noscript "
    "object picture script select source style svg template textarea title track video".split()
)
CLASSES = {"cover", "confidential", "level-2", "level-3", "page-break"}
SECTIONS = {"data-section", "data-section-en", "data-section-fr"}
TEXT_BOUNDARIES = HEADINGS | set(
    "blockquote br caption dd div dl dt hr li ol p pre section table td th tr ul".split()
)

COLOR = re.compile(
    r"#[0-9a-f]{3,8}|[a-z]{3,20}|"
    r"rgba?\(\s*(?:[0-9]{1,3}\s*,\s*){2}[0-9]{1,3}(?:\s*,\s*(?:0|1|0?\.[0-9]{1,3}))?\s*\)"
)
MEASURE = re.compile(r"([0-9]{1,3}(?:\.[0-9]{1,2})?)(pt|px|em|rem|%)")
FONT_NAME = r"""(?:[a-z0-9 -]{1,35}|"[a-z0-9 -]{1,35}"|'[a-z0-9 -]{1,35}')"""
FONT = re.compile(rf"{FONT_NAME}(?:\s*,\s*{FONT_NAME}){{0,3}}", re.I)
FONT_SIZES = {
    "xx-small": "6.75pt",
    "x-small": "7.5pt",
    "small": "9.75pt",
    "medium": "12pt",
    "large": "13.5pt",
    "x-large": "18pt",
    "xx-large": "24pt",
    "xxx-large": "36pt",
    "-webkit-xxx-large": "36pt",
}
DECORATION = {
    "none",
    "underline",
    "line-through",
    "underline line-through",
    "line-through underline",
}
CHOICES = {
    "text-align": {"left", "right", "center", "justify", "start", "end"},
    "font-style": {"normal", "italic", "oblique"},
    "font-weight": {"normal", "bold", *map(str, range(100, 1000, 100))},
    "text-decoration": DECORATION,
    "text-decoration-line": DECORATION,
    "vertical-align": {"baseline", "sub", "super", "top", "middle", "bottom"},
    "white-space": {"normal", "pre", "pre-wrap", "pre-line", "break-spaces"},
}
MEASURE_LIMITS = {
    "font-size": {"pt": 96, "px": 128, "em": 8, "rem": 8, "%": 800},
    "margin-left": {"pt": 144, "px": 192, "em": 16, "rem": 16, "%": 50},
    "width": {"pt": 520, "px": 694, "%": 100},
}
NUMERIC_ATTRIBUTES = {
    "td": ("colspan", "rowspan"),
    "th": ("colspan", "rowspan"),
    "col": ("span",),
    "colgroup": ("span",),
    "ol": ("start",),
}


def _style_value(name, value):
    if name in CHOICES:
        return value in CHOICES[name]
    if name in {"background-color", "color"}:
        return bool(COLOR.fullmatch(value))
    if name == "font-family":
        return bool(FONT.fullmatch(value))
    measure = MEASURE.fullmatch(value)
    if not measure:
        return False
    quantity, unit = measure.groups()
    limit = MEASURE_LIMITS.get(name, {}).get(unit, 0)
    return 0 < float(quantity) <= limit


def _link(value):
    if len(value) > 2048 or any(character.isspace() or ord(character) < 32 for character in value):
        return False
    try:
        url = urlsplit(value)
        return bool(
            (
                url.scheme in {"https", "http"}
                and url.hostname
                and not url.username
                and "\\" not in url.netloc
            )
            or (url.scheme == "mailto" and "@" in url.path and not url.netloc)
        )
    except ValueError:
        return False


def _attributes(node, *, keep_links, mask_pattern=None):
    raw = dict(node.attrib)
    node.attrib.clear()
    declarations = raw.get("style", "").split(";")
    if node.tag == "font":
        node.tag = "span"
        declarations.extend(("color:" + raw.get("color", ""), "font-family:" + raw.get("face", "")))
        if raw.get("size") in {"1", "2", "3", "4", "5", "6", "7"}:
            sizes = (8, 10, 12, 14, 18, 24, 36)
            declarations.append(f"font-size:{sizes[int(raw['size']) - 1]}pt")
    align = raw.get("align", "").strip().lower()
    if align:
        declarations.insert(0, "text-align:" + align)
    style = {}
    for declaration in declarations:
        name, _, value = declaration.partition(":")
        name, value = name.strip().lower(), value.strip()
        if mask_pattern is not None and (name == "font-family" or mask_pattern.search(value)):
            continue
        if name != "font-family":
            value = value.lower()
        if name == "font-size":
            value = FONT_SIZES.get(value, value)
        if _style_value(name, value):
            style[name] = value
    if style:
        node.set("style", "; ".join(f"{name}: {value}" for name, value in style.items()))
    classes = [item for item in raw.get("class", "").split() if item in CLASSES]
    if classes:
        node.set("class", " ".join(classes))
    if keep_links and node.tag == "a" and _link(raw.get("href", "")):
        node.set("href", raw["href"])
        node.set("rel", "noopener noreferrer")
    if node.tag in HEADINGS:
        for key in sorted(SECTIONS & raw.keys()):
            if re.fullmatch(r"[\w -]{1,128}", raw[key]):
                node.set(key, raw[key])
    for key in NUMERIC_ATTRIBUTES.get(node.tag, ()):
        value = raw.get(key, "")
        if key == "colspan" and value.isdecimal() and (len(value) > 4 or int(value) > 63):
            raise ValueError("Report tables support at most 63 columns, including spans.")
        if re.fullmatch(r"[0-9]{1,4}", value) and 0 < int(value) <= (
            9999 if key == "start" else 100
        ):
            node.set(key, str(int(value)))


def _body(node):
    return escape(node.text or "", quote=False) + "".join(
        html.tostring(child, encoding="unicode") for child in node
    )


def _sanitize_tree(body, *, previous_title="", title="", keep_links=True, mask_pattern=None):
    if not isinstance(body, str):
        raise ValueError("Report body must be HTML text.")
    if len(body) > MAX_BYTES or len(body.encode("utf-8")) > MAX_BYTES:
        raise ValueError("The report body exceeds 32 MiB.")
    # libxml silently discards text nodes over 10 MB in its default HTML mode.
    # The report's byte limit above bounds input before parsing.
    parser = html.HTMLParser(no_network=True, remove_comments=True, huge_tree=True)
    node = html.fragment_fromstring(body, create_parent="div", parser=parser)
    if any(error.type_name == "ERR_RESOURCE_LIMIT" for error in parser.error_log):
        raise ValueError("This report exceeds the HTML parser's nesting limit.")
    for child in reversed(list(node.iterdescendants())):
        if not isinstance(child.tag, str) or child.tag in DISCARD:
            child.drop_tree()
        elif child.tag not in ELEMENTS:
            child.drop_tag()
        else:
            _attributes(child, keep_links=keep_links, mask_pattern=mask_pattern)
    from fireblade.web.rich_word import _table_layout

    for table in node.iter("table"):
        _table_layout(table)
    if previous_title and previous_title != title:
        cover = node.find("section[@class='cover']/p")
        if cover is not None and cover.text_content() == previous_title:
            parts = next(_text_groups(cover, boundaries=()))
            _replace_text(parts, re.compile(re.escape(previous_title)), lambda _: title)
    return node


def _sanitize(body, *, previous_title="", title=""):
    clean = _body(_sanitize_tree(body, previous_title=previous_title, title=title))
    if len(clean.encode("utf-8")) > MAX_BYTES:
        raise ValueError("The report body exceeds 32 MiB.")
    return clean


def _markup(draft, body, *, anonymous=False):
    layout = ' data-layout="anonymous"' if anonymous else ""
    return (
        f'<!doctype html><html lang="{draft["language"]}" data-report-draft="true"{layout}>'
        f'<head><meta charset="utf-8"><title>{escape(draft["title"], quote=False)}</title>'
        f"<style>{STYLE}</style></head><body>{body}</body></html>"
    )


def _text_groups(body, *, boundaries=TEXT_BOUNDARIES):
    """Collect adjacent text runs while respecting paragraph, line and cell boundaries."""
    group = []
    for event, node in etree.iterwalk(body, events=("start", "end")):
        if event == "end" and node is body:
            break
        if node.tag in boundaries and group:
            yield group
            group = []
        attribute = "text" if event == "start" else "tail"
        if text := getattr(node, attribute):
            group.append((node, attribute, text))
    if group:
        yield group


def _replace_text(parts, pattern, replacement):
    text = "".join(value for _, _, value in parts)
    ends = list(accumulate(len(value) for _, _, value in parts))
    changed = {}
    for match in pattern.finditer(text):
        start, end = match.span()
        first = bisect_right(ends, start)
        last = bisect_left(ends, end)
        alias = replacement(match)
        for index in range(first, last + 1):
            if index not in changed:
                changed[index] = (StringIO(), 0)
            output, used = changed[index]
            part = parts[index][2]
            offset = ends[index] - len(part)
            if index == first:
                output.write(part[used : start - offset])
                output.write(alias)
            changed[index] = (output, min(len(part), end - offset))
    for index, (output, used) in changed.items():
        node, attribute, value = parts[index]
        setattr(node, attribute, output.getvalue() + value[used:])


def _export_markup(draft, rules):
    pattern, aliases = compile_rules([] if rules is None else rules)
    body = _sanitize_tree(draft["body"], keep_links=pattern is None, mask_pattern=pattern)
    title = draft["title"]
    markup = _markup(draft, _body(body), anonymous=pattern is not None)
    if pattern is None:
        return markup, title, 0

    masked, size = 0, len(markup)
    escaped_sizes = [len(escape(alias, quote=False)) for alias in aliases]

    def replacement(match):
        nonlocal masked, size
        index = int(match.lastgroup[1:])
        masked += 1
        size += max(0, escaped_sizes[index] - len(match.group()))
        if size > MAX_BYTES:
            raise ValueError("The masked report is too large. Shorten its replacement values.")
        return aliases[index]

    title = pattern.sub(replacement, title)
    for group in _text_groups(body):
        _replace_text(group, pattern, replacement)
    for node in body.iter(*HEADINGS):
        for key in SECTIONS.intersection(node.attrib):
            if pattern.search(node.get(key)):
                del node.attrib[key]
    return _markup({**draft, "title": title}, _body(body), anonymous=True), title, masked


def _summary(draft):
    return {key: draft[key] for key in SUMMARY}


def _full(draft, body):
    return {
        **_summary(draft),
        **{key: draft[key] for key in COUNTS},
        **({"scope": draft["scope"]} if "scope" in draft else {}),
        "body": body,
        "html": _markup(draft, body),
    }


def _locations(folder):
    # Each transfer puts case-local files under case-extra, including files from a previous import.
    while folder.is_dir() and not folder.is_symlink():
        directory = folder / DIRECTORY
        if directory.is_symlink():
            raise ValueError("Invalid report draft location.")
        if directory.is_dir():
            yield directory
        folder = folder / "case-extra"


def _path(folder, draft):
    if not IDENTIFIER.fullmatch(draft):
        raise HTTPException(404, "Report draft not found.")
    for directory in _locations(folder):
        path = directory / (draft + ".json")
        if path.is_file():
            return path
    raise HTTPException(404, "Report draft not found.")


def validate_title(value, *, optional=False):
    clean = _text(value, "Report title", 240, allow_empty=optional)
    if any(ord(character) < 32 for character in clean):
        raise ValueError("Report title must fit on one line.")
    return clean


def _validate_scope(scope):
    detectors = ("detector_groups", "detector_hits")
    if not isinstance(scope, dict) or scope.keys() != SCOPE_COUNTS | {
        *detectors,
        "detector_summary_included",
        "rationale",
    }:
        raise ValueError("Invalid report generation scope.")
    if (
        type(scope["detector_summary_included"]) is not bool
        or any(
            type(scope[key]) is not int or not 0 <= scope[key] <= 2**63 - 1 for key in SCOPE_COUNTS
        )
        or any(
            scope[key] is not None
            and (type(scope[key]) is not int or not 0 <= scope[key] <= 2**63 - 1)
            for key in detectors
        )
    ):
        raise ValueError("Invalid report generation counts.")
    reasons = scope["rationale"]
    if (
        not isinstance(reasons, dict)
        or reasons.keys() != SCOPE_REASONS
        or any(
            not isinstance(value, str) or not 0 < len(value) <= 500 for value in reasons.values()
        )
    ):
        raise ValueError("Invalid report generation rationale.")


def _validate_draft(draft, identifier):
    if (
        not isinstance(draft, dict)
        or draft.get("version") != 1
        or draft.get("id") != identifier
        or draft.get("language") not in ("en", "fr")
        or type(draft.get("revision")) is not int
        or draft["revision"] < 1
        or not isinstance(draft.get("body"), str)
        or any(type(draft.get(key)) is not int or draft[key] < 0 for key in COUNTS)
    ):
        raise ValueError("Invalid report draft file.")
    validate_title(draft["title"])
    if "scope" in draft:
        _validate_scope(draft["scope"])
    if datetime.fromisoformat(draft["updated"]).tzinfo is None:
        raise ValueError("Invalid report draft date.")


def _read(path):
    if path.is_symlink() or path.stat().st_size > MAX_DRAFT_FILE:
        raise ValueError("Invalid report draft file.")
    draft = json.loads(path.read_text(encoding="utf-8"))
    _validate_draft(draft, path.stem)
    return draft


def _check_revision(draft, requested):
    if type(requested) is not int or requested < 1:
        raise ValueError("A saved draft revision is required.")
    if requested != draft["revision"]:
        raise HTTPException(409, "This report draft changed. Reopen it to get the latest revision.")


def _create(folder, source, title, language, body):
    draft = {
        "version": 1,
        "id": uuid4().hex,
        "title": validate_title(title),
        "language": language,
        "revision": 1,
        "updated": now(),
        "body": body,
        **{key: source[key] for key in COUNTS},
    }
    if "scope" in source:
        draft["scope"] = source["scope"]
    _validate_draft(draft, draft["id"])
    directory = next(_locations(folder), folder / DIRECTORY)
    directory.mkdir(mode=0o700, exist_ok=True)
    write_json(directory / (draft["id"] + ".json"), draft, max_bytes=MAX_DRAFT_FILE)
    return _full(draft, body)


def _import_writer(library, identifier, draft, revision, title, stream):
    with _case(library, identifier) as folder:
        current = _read(_path(folder, draft))
        _check_revision(current, revision)
        suffix = " — copie ODT" if current["language"] == "fr" else " — ODT copy"
        title = (
            validate_title(title, optional=True) or current["title"][: 240 - len(suffix)] + suffix
        )
    try:
        body = _sanitize(writer_import.editable_body(stream, allow_link=_link))
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc
    with _case(library, identifier, write=True) as folder:
        current = _read(_path(folder, draft))
        _check_revision(current, revision)
        return _create(folder, current, title, current["language"], body)


@contextmanager
def _case(library, identifier, *, write=False):
    try:
        folder = library.library.folder(identifier)
        if not folder.is_dir():
            raise HTTPException(404, "Case or report draft not found.")
        with library._lock:
            gate = library._case_operations.setdefault(identifier, RLock())
        with gate:
            library.library.read(identifier)
            with library.library.lock(identifier) if write else nullcontext():
                yield folder
    except FileNotFoundError as exc:
        raise HTTPException(404, "Case or report draft not found.") from exc
    except (ServiceError, ValueError, OSError, KeyError, TypeError) as exc:
        raise HTTPException(400, _english(exc)) from exc


def register(app, library):
    base = "/api/cases/{identifier}/report-drafts"

    @app.get(base)
    def list_drafts(identifier: str):
        with _case(library, identifier) as folder:
            drafts = {}
            seen = set()
            warnings = []
            for directory in _locations(folder):
                for path in directory.glob("*.json"):
                    if IDENTIFIER.fullmatch(path.stem) and path.stem not in seen:
                        seen.add(path.stem)
                        try:
                            drafts[path.stem] = _summary(_read(path))
                        except (OSError, ValueError, KeyError, TypeError):
                            warnings.append(
                                f"Report draft {path.stem} is unreadable and was omitted. Its saved file was retained."
                            )
            return {
                "drafts": sorted(drafts.values(), key=lambda item: item["updated"], reverse=True),
                **({"warnings": warnings} if warnings else {}),
            }

    @app.post(base, status_code=201)
    def create_draft(identifier: str, payload: dict | None = None):
        payload = payload or {}
        with _case(library, identifier, write=True) as folder:
            if "preview_token" in payload:
                token = payload["preview_token"]
                generated = library._reviewed_client_preview(identifier, token)
            else:
                generated = library.client_report(
                    identifier,
                    title=validate_title(payload.get("title", ""), optional=True),
                    description=_text(
                        payload.get("description", ""), "Description", 10000, allow_empty=True
                    ),
                    analyst=_text(payload.get("analyst", ""), "Analyst", 240, allow_empty=True),
                    language=payload.get("language", "en"),
                    include_findings=payload.get("findings") is True,
                    include_coverage=payload.get("coverage") is True,
                    preview=True,
                )
                token = generated["preview_token"]
            document = html.document_fromstring(
                generated["html"], parser=html.HTMLParser(no_network=True, huge_tree=True)
            )
            body = _sanitize(_body(document.find("body")))
            made = _create(folder, generated, generated["title"], document.get("lang"), body)
            with library._lock:
                library._client_previews.pop(token, None)
            return made

    @app.get(base + "/{draft}")
    def open_draft(identifier: str, draft: str):
        with _case(library, identifier) as folder:
            current = _read(_path(folder, draft))
            return _full(current, _sanitize(current["body"]))

    @app.post(
        base + "/{draft}/writer-import",
        status_code=201,
        summary="Import an ODT copy as a new draft",
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "multipart/form-data": {
                        "schema": {
                            "type": "object",
                            "required": ["file", "revision"],
                            "properties": {
                                "file": {"type": "string", "format": "binary"},
                                "revision": {"type": "integer", "minimum": 1},
                                "title": {"type": "string", "maxLength": 240},
                            },
                        }
                    }
                },
            }
        },
    )
    async def writer_revision(identifier: str, draft: str, request: Request):
        if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
            raise HTTPException(400, "Upload an ODT file as multipart form data.")

        async def limited_stream():
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > writer_import.MAX_UPLOAD + 64 * 1024:
                    raise MultiPartException("The ODT file exceeds 16 MiB.")
                yield chunk

        try:
            form = await MultiPartParser(
                request.headers, limited_stream(), max_files=1, max_fields=2, max_part_size=4096
            ).parse()
        except MultiPartException as exc:
            raise HTTPException(400, str(exc)) from exc
        try:
            if len(form.multi_items()) != len(form) or not form.keys() <= {
                "file",
                "revision",
                "title",
            }:
                raise HTTPException(400, "The ODT form contains duplicate or unknown fields.")
            file, revision, title = form.get("file"), form.get("revision"), form.get("title", "")
            if (
                not isinstance(file, UploadFile)
                or not isinstance(revision, str)
                or not re.fullmatch(r"[1-9][0-9]{0,17}", revision)
                or not isinstance(title, str)
            ):
                raise HTTPException(400, "Choose an ODT file and its saved draft revision.")
            if not (file.filename or "").lower().endswith(".odt"):
                raise HTTPException(400, "Choose an ODT file with the .odt extension.")
            return await run_in_threadpool(
                _import_writer, library, identifier, draft, int(revision), title, file.file
            )
        finally:
            await form.close()

    @app.put(base + "/{draft}")
    def save_draft(identifier: str, draft: str, payload: dict, request: Request):
        with _case(library, identifier, write=True) as folder:
            path = _path(folder, draft)
            current = _read(path)
            _check_revision(current, payload.get("revision"))
            title = validate_title(payload.get("title"))
            body = _sanitize(payload.get("body"), previous_title=current["title"], title=title)
            current.update(title=title, body=body, revision=current["revision"] + 1, updated=now())
            _validate_draft(current, draft)
            write_json(path, current, max_bytes=MAX_DRAFT_FILE)
            if request.headers.get("prefer") == "return=minimal":
                return _summary(current)
            return _full(current, body)

    @app.post(base + "/{draft}/export")
    def export_draft(identifier: str, draft: str, payload: dict):
        with _case(library, identifier) as folder:
            current = _read(_path(folder, draft))
            _check_revision(current, payload.get("revision"))
            output_format = payload.get("format") or "html"
            if output_format not in ("html", "docx", "pdf", "odt"):
                raise ValueError("Choose HTML, PDF, DOCX or ODT for the report.")
            markup, title, masked = _export_markup(current, payload.get("redactions"))
            if payload.get("preview") is True:
                return {"html": markup, "title": title, "masked": masked}
            return library._write_client_report(
                identifier,
                {
                    **{key: current[key] for key in COUNTS},
                    **({"scope": current["scope"]} if "scope" in current else {}),
                    "html": markup,
                    "title": title,
                    "replacements": masked,
                    "template_token": payload.get("template_token") or "",
                },
                output_format,
            )
