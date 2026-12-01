"""Case-local Office templates selected for an export."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZipFile

DIRECTORY = ".export-templates"
MAX_BYTES = 16 * 1024**2
MAX_EXPANDED_BYTES = 96 * 1024**2
FORMATS = {
    "report": ("docx", "word/document.xml"),
    "intake": ("docx", "word/document.xml"),
    "destruction": ("docx", "word/document.xml"),
    "tracking": ("xlsx", "xl/workbook.xml"),
}
INVALID = "Choose a readable, macro-free Office template."


def validate(body, document):
    from lxml.etree import XMLParser, fromstring

    try:
        with ZipFile(BytesIO(body)) as archive:
            members = archive.infolist()
            if len(members) > 4000 or sum(item.file_size for item in members) > MAX_EXPANDED_BYTES:
                raise ValueError("The Office template expands beyond the supported size.")
            names = set()
            for item in members:
                name = item.filename
                key = name.casefold()
                if (
                    key in names
                    or name.startswith("/")
                    or "\\" in name
                    or ".." in PurePosixPath(name).parts
                    or item.flag_bits & 1
                    or "vbaproject" in key
                    or "/activex/" in "/" + key
                ):
                    raise ValueError(INVALID)
                names.add(key)
            if document not in names or "[content_types].xml" not in names:
                raise ValueError(INVALID)
            parser = XMLParser(resolve_entities=False, no_network=True)
            content_types = archive.read("[Content_Types].xml")
            if b"macroenabled" in content_types.lower():
                raise ValueError(INVALID)
            for item in members:
                data = archive.read(item)
                if item.filename.lower().endswith((".xml", ".rels")):
                    tree = fromstring(data, parser=parser)
                    if tree.getroottree().docinfo.doctype:
                        raise ValueError(INVALID)
    except (BadZipFile, KeyError, OSError, RuntimeError, SyntaxError) as exc:
        raise ValueError(INVALID) from exc

    # A ZIP with plausible filenames and XML is not necessarily an Office document.
    # Verify the package relationships before replacing a usable local selection.
    try:
        if document == "word/document.xml":
            from docx import Document

            Document(BytesIO(body))
        else:
            from openpyxl import load_workbook

            book = load_workbook(BytesIO(body), read_only=True, keep_links=False, data_only=True)
            book.close()
    except Exception as exc:
        raise ValueError(INVALID) from exc


def _path(folder, kind):
    if kind not in FORMATS:
        raise ValueError("Unknown export template type.")
    directory = folder / DIRECTORY
    path = directory / (kind + "." + FORMATS[kind][0])
    if directory.is_symlink() or path.is_symlink():
        raise ValueError("Invalid export template location.")
    return path


def store(folder, kind, filename, stream):
    path = _path(folder, kind)
    name = Path((filename or "").replace("\\", "/")).name
    if not name or Path(name).suffix.casefold() != path.suffix:
        raise ValueError(f"Choose a {path.suffix.upper()[1:]} template for this export.")
    body = stream.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("The Office template exceeds 16 MiB.")
    validate(body, FORMATS[kind][1])
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as pending:
        temporary = Path(pending.name)
        try:
            pending.write(body)
            pending.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return {"token": sha256(body).hexdigest(), "name": name[:240]}


def selected(folder, kind, token):
    if not token:
        return None
    if not isinstance(token, str) or len(token) != 64:
        raise ValueError("The Office template selection is invalid.")
    try:
        with _path(folder, kind).open("rb") as stream:
            body = stream.read(MAX_BYTES + 1)
    except FileNotFoundError as exc:
        raise ValueError("Import the Office template again for this case.") from exc
    if len(body) > MAX_BYTES or sha256(body).hexdigest() != token:
        raise ValueError("The Office template changed. Import it again or use the generic layout.")
    return body
