"""Recognize recorded executable usage and configuration fields for the lineage inspector."""

import re
from pathlib import PureWindowsPath
from xml.etree import ElementTree

CONTEXT_FIELDS = {
    "servicefilename",
    "taskcontent",
    "taskcontentnew",
    "srumtable",
    "srumrecord",
    "exeinfo",
    "appid",
    "sid",
    "servicename",
    "pathname",
    "binarypathname",
    "imagepath",
    "servicetype",
    "description",
    "taskname",
    "tasktorun",
    "execute",
    "taskaction",
    "taskpath",
    "actions",
    "application",
}


def configuration_images(fields):
    """Use a producer-specific combination of columns, including in merged analyses."""
    if "srumtable" in fields or {"exeinfo", "appid"} <= fields:
        yield "SRUM", ("exeinfo", "application")
    if "servicename" in fields:
        yield "Windows service", ("binarypathname", "pathname", "imagepath", "servicefilename")
    if "taskname" in fields:
        yield (
            "Scheduled task",
            ("tasktorun", "execute", "taskaction", "actions", "taskcontentnew", "taskcontent"),
        )


def task_command(xml):
    # The task schema carries an executable path and its arguments separately.
    if len(xml) > 65536 or "<!" in xml:
        return ""
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError:
        return ""
    ns = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
    if root.tag != ns + "Task":
        return ""
    commands = root.findall(f"{ns}Actions/{ns}Exec/{ns}Command")
    return (commands[0].text or "").strip() if len(commands) == 1 else ""


def executable(command):
    """Read the executable token, never a path embedded in another program's arguments."""
    match = re.match(r'^"([^"]+)"(?:\s|$)|^([^\s"]+)(?:\s|$)', command.strip())
    return (match[1] or match[2]) if match else ""


def context_values(values, first):
    families = []
    for family, fields in configuration_images(set(values)):
        key = next((name for name in fields if values.get(name)), None)
        if key and (value := first(values, key)):
            if key in ("taskcontentnew", "taskcontent"):
                value = task_command(value)
            image = (
                value
                if family == "SRUM" or key in ("execute", "taskcontentnew", "taskcontent")
                else executable(value)
            )
            if not image:
                continue
            title = first(values, "servicename", "taskname") or image
            families.append((family, image, title, value))
    return families[0] if len(families) == 1 else ("", "", "", "")


def windows_path(path):
    clean = path.strip('"').replace("/", "\\")
    for prefix in ("\\\\?\\", "\\??\\"):
        if clean.startswith(prefix) and re.match(r"[a-z]:\\", clean[len(prefix) :], re.I):
            clean = clean[len(prefix) :]
            break
    return PureWindowsPath(clean)


def qualified_path(value):
    path = windows_path(value)
    return bool(path.anchor) or len(path.parts) > 1


def image_aliases(values, fields):
    """Retain the most specific original spelling and veto incompatible aliases."""
    names = [name for field in fields for name in values.get(field, ())]
    if not names:
        return "", False
    preferred = next((name for name in names if qualified_path(name)), names[0])
    return preferred, any(not images_match(preferred, name) for name in names)


def images_match(left, right, *, require_path=False):
    if left.startswith("/") or right.startswith("/"):
        if left.startswith("/") and right.startswith("/"):
            return left == right
        return not require_path and left.rsplit("/", 1)[-1] == right.rsplit("/", 1)[-1]
    first, second = windows_path(left), windows_path(right)
    if not first.name or not second.name:
        return False
    if require_path:
        return first.is_absolute() and second.is_absolute() and first == second
    if qualified_path(left) and qualified_path(right):
        return first == second
    return first.name.casefold() == second.name.casefold()
