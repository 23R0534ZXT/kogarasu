"""Public capabilities from the shipped controls, independent of cases and runtime state."""

import json
import re
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path

from fireblade.core.profile_catalog import CATALOG
from fireblade.core.profiles import PROFILES

STATIC = Path(__file__).with_name("static")
VOID = set("area base br col embed hr img input link meta param source track wbr".split())
VIEWS = {
    "cases": "Cases",
    "imports": "Imports",
    "disks": "Disk explorer",
    "recovery": "Files & recovery",
    "memory": "Memory",
    "analysis": "Analyses",
    "timeline": "Timeline",
    "graph": "Findings",
    "hayabusa": "Findings",
    "ioc": "Findings",
    "actions": "Actions & tracking",
}
MENUS = {
    "case": ("Cases", "Case menu"),
    "analysis": ("Analyses", "Analysis menu"),
    "edit": ("Analyses", "Edit menu"),
    "filters": ("Analyses", "Filters menu"),
    "grid": ("Analyses", "Analyses › Grid menu"),
    "detection": ("Findings", "Detection menu"),
    "findings": ("Findings", "Findings menu"),
    "exporter": ("Reports & exports", "Export menu"),
    "view": ("Workspace & help", "View menu"),
    "help": ("Workspace & help", "Help menu"),
    "timeline-record": ("Timeline", "Timeline › record menu"),
}
DIALOGS = {
    "Cases": ("case", "case-information", "client", "destroy", "history", "resume-investigation"),
    "Imports": (
        "import-source",
        "import",
        "import-progress",
        "retry",
        "collected-preview",
        "coverage",
        "coverage-plan",
    ),
    "Disk explorer": ("disk",),
    "Memory": (
        "memory-image",
        "memory-archive",
        "memory-label",
        "memory-remove-source",
        "memory-indicator",
        "memory-journal",
        "memory-symbol",
        "memory-run",
        "memory-yara-library",
    ),
    "Analyses": (
        "integrity",
        "grid-go",
        "rowheight",
        "analyses",
        "sort",
        "summaries",
        "expression",
        "cell",
        "case-bookmarks",
        "prefs",
        "views",
        "rules",
        "derived-check",
        "derived",
        "search",
        "columns",
        "column-values",
        "recmd",
        "quick-marks",
        "table-group",
        "group",
    ),
    "Timeline": ("date", "timeline-note", "source-row"),
    "Findings": ("alert-evidence", "detrules", "graph-node", "pivot"),
    "Actions & tracking": ("action", "tracking", "hypotheses"),
    "Reports & exports": ("incident", "report", "report-drafts", "draft-create", "draft-export"),
    "Workspace & help": (
        "settings",
        "help",
        "palette",
        "shortcuts",
        "messages",
        "compat",
        "about",
        "artifact-review",
        "checklist-evidence",
    ),
}
DIALOG_AREA = {key + "-modal": area for area, keys in DIALOGS.items() for key in keys}
PURPOSE = {
    "Cases": "Manage cases",
    "Imports": "Collect and verify evidence",
    "Disk explorer": "Collect and verify evidence",
    "Files & recovery": "Collect and verify evidence",
    "Memory": "Trace events and relationships",
    "Analyses": "Read and organize records",
    "Timeline": "Trace events and relationships",
    "Findings": "Detect and hunt",
    "Actions & tracking": "Document and coordinate",
    "Reports & exports": "Report and hand off",
    "Workspace & help": "Configure and navigate",
}
SKIP_LABELS = {"close", "cancel", "ok", "yes", "no", "x", "×", "✕", "+", "−", "…", "apply", "save"}
SUBVIEWS = {
    "sub-actions": "Actions",
    "sub-indicators": "Indicators",
    "sub-entities": "Machines & accounts",
    "sub-tracking": "Investigation log",
}
SKIP_AREAS = {"ask-modal", "feature-dialog", "feature-menu-form"}


class Element:
    def __init__(self, tag, attrs, parent=None):
        self.tag, self.attrs, self.parent, self.children = tag, dict(attrs), parent, []

    def text(self, exclude=()):
        return " ".join(
            item if isinstance(item, str) else item.text(exclude)
            for item in self.children
            if isinstance(item, str)
            or (item.tag not in exclude and "key" not in item.attrs.get("class", "").split())
        )

    def parents(self):
        node = self
        while node:
            yield node
            node = node.parent


class Surface(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.stack = [Element("root", {})]
        self.elements = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        node = Element(tag, attrs, self.stack[-1])
        self.stack[-1].children.append(node)
        self.elements.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, text):
        self.stack[-1].children.append(text)


def clean(text):
    return " ".join((text or "").split()).strip().removesuffix("…").rstrip(".").strip()


def purpose_for(area, name):
    text = name.casefold()
    if any(
        word in text for word in ("export", "report", "certificate", "portable case", "workbook")
    ):
        return "Report and hand off"
    if any(
        word in text
        for word in ("graph", "correlation", "process lineage", "launched this process")
    ):
        return "Trace events and relationships"
    if any(word in text for word in ("bookmark", "hypothes", "observation", "notes", "checklist")):
        return "Document and coordinate"
    if any(word in text for word in ("shortcut", "preferences", "palette", "appearance")):
        return "Configure and navigate"
    return PURPOSE[area]


def collect(html):
    """Read the static template. Imported values and row contents never enter the index."""
    guide = json.loads((STATIC / "feature-guide.json").read_text(encoding="utf-8"))
    elements = Surface(html).elements
    labels = {
        n.attrs["for"]: clean(n.text(("select", "input")))
        for n in elements
        if n.tag == "label" and n.attrs.get("for")
    }
    headings = {}
    for node in elements:
        if node.tag in ("h2", "h3", "h4"):
            for ancestor in node.parents():
                if (key := ancestor.attrs.get("id", "")).endswith("-modal"):
                    headings.setdefault(key, clean(node.text()))
                    break

    entries = {}

    def add(name, area, where, description="", aliases=(), includes=(), action=""):
        name = clean(name)
        if not name or len(name) > 160 or name.casefold() in SKIP_LABELS:
            return
        feature = entries.setdefault(
            (area, name.casefold()),
            {
                "name": name,
                "workspace": area,
                "purpose": purpose_for(area, name),
                "where": [],
                "description": "",
                "aliases": [],
                "includes": [],
                "action": "",
            },
        )
        if where and where not in feature["where"]:
            feature["where"].append(where)
        if description and not feature["description"]:
            feature["description"] = description
        for key, values in (("aliases", aliases), ("includes", includes)):
            for value in values:
                if value and value not in feature[key]:
                    feature[key].append(value)
        if action:
            feature["action"] = action
        return feature

    def area_for(node):
        for ancestor in node.parents():
            key = ancestor.attrs.get("id", "")
            if key in SKIP_AREAS:
                return None
            if key in SUBVIEWS:
                return "Actions & tracking", f"Actions & tracking › {SUBVIEWS[key]}"
            if key == "row-menu":
                return "Analyses", "Analyses › right-click a row or cell"
            if key == "tree-menu" or key == "artifacts":
                return "Imports", "Artifacts panel"
            if key == "timeline-record-menu":
                return "Timeline", "Timeline › record menu"
            if key in headings:
                area = DIALOG_AREA.get(key, "Workspace & help")
                return area, f"{area} › {headings[key]}"
            if key.endswith("-view") and key[:-5] in VIEWS:
                area = VIEWS[key[:-5]]
                return area, {
                    "graph-view": "Findings › Attack graph",
                    "hayabusa-view": "Findings › Hayabusa findings",
                    "ioc-view": "Findings › IOC hunting",
                }.get(key, area)
            if (menu := ancestor.attrs.get("data-for")) in MENUS:
                return MENUS[menu]
        return "Workspace & help", "Workspace"

    for node in elements:
        attrs = node.attrs
        key = attrs.get("id", "")
        if key in headings and key not in SKIP_AREAS:
            area = DIALOG_AREA.get(key, "Workspace & help")
            add(headings[key], area, f"{area} › {headings[key]}")
        tab = attrs.get("data-tab")
        if tab:
            area = VIEWS.get("analysis" if tab == "analyses" else tab, "Findings")
            add(area, area, f"Workspace tabs › {area}")
            continue
        if (
            node.tag not in ("button", "input", "select", "textarea", "summary")
            and "data-act" not in attrs
            and "data-sub" not in attrs
        ):
            continue
        if attrs.get("type") == "hidden" or not (area := area_for(node)):
            continue
        raw = (
            clean(node.text(("select", "option", "input")))
            if node.tag not in ("select", "input", "textarea")
            else ""
        )
        parent_label = next((p for p in node.parents() if p.tag == "label"), None)
        if raw and not any(letter.isalnum() for letter in raw):
            raw = attrs.get("title") or ""
        label = (
            attrs.get("aria-label")
            or raw
            or labels.get(key)
            or (clean(parent_label.text(("select", "option", "input"))) if parent_label else "")
            or attrs.get("title")
        )
        if not label or clean(label).casefold() in SKIP_LABELS:
            continue
        area_name, context = area
        name = clean(label)
        # Prefer an icon’s tooltip. A generic glyph alone cannot be searched by name.
        if not any(letter.isalnum() for letter in name):
            continue
        options = [
            clean(option.text())
            for option in node.children
            if not isinstance(option, str) and option.tag == "option"
        ]
        if attrs.get("data-act") == "profile-apply":
            # Use only profiles shipped with the application. An analyst's installed plugins are private.
            options.extend(sorted({p.name for p in PROFILES} | {p["name"] for p in CATALOG}))
        key_hint = next(
            (
                child.text()
                for child in node.children
                if isinstance(child, Element) and "key" in child.attrs.get("class", "").split()
            ),
            "",
        )
        description = clean(attrs.get("title"))
        if description == name:
            description = ""
        modal = next(
            (p.attrs.get("id") for p in node.parents() if p.attrs.get("id") in headings), None
        )
        if modal:
            # Settings and actions inside a dialog stay discoverable under its feature.
            add(headings[modal], area_name, context, includes=[name, *options])
        else:
            add(
                name,
                area_name,
                f"{context} › {name}" if name != context else context,
                description,
                aliases=[key_hint, raw] if raw and raw != name else [key_hint],
                includes=options,
            )

    for entry in guide["features"]:
        feature = add(
            entry["name"],
            entry["workspace"],
            entry["where"],
            aliases=entry.get("aliases", []),
            action=entry.get("action", ""),
        )
        feature["description"] = entry["description"]
        feature["where"].remove(entry["where"])
        feature["where"].insert(0, entry["where"])
    for item in entries.values():
        for pattern, aliases in guide["synonyms"].items():
            if re.search(pattern, item["name"], re.I):
                item["aliases"].extend(word for word in aliases if word not in item["aliases"])
    return sorted(entries.values(), key=lambda item: (item["workspace"], item["name"].casefold()))


@lru_cache(maxsize=1)
def catalogue():
    return {"features": collect((STATIC / "index.html").read_text(encoding="utf-8"))}


def register(app):
    app.get("/api/features")(catalogue)
