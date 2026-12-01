"""Literal masking of client-report text, including the document title."""

import html
import re

from fireblade.core.case_workspace import _text
from fireblade.core.client_report import MAX_BYTES

MASK = "***"
_TAG = re.compile(r"(<[^>]*>)")


def compile_rules(rules):
    """Validate literal masks and map each regex alternative to its replacement."""
    if not isinstance(rules, list) or len(rules) > 100:
        raise ValueError("A client report can use up to 100 redaction rules.")
    replacements = {}
    seen = set()
    for rule in rules:
        if not isinstance(rule, dict):
            raise ValueError("Each redaction needs a value.")
        original = _text(rule.get("value"), "Text to mask", 1024)
        replacement = _text(rule.get("replacement", ""), "Replacement", 300, allow_empty=True)
        key = original.casefold()
        if key in seen:
            raise ValueError("Each value can only be masked once.")
        seen.add(key)
        replacements[original] = replacement or MASK
    if not replacements:
        return None, []

    # Prefer longer literals when selected values overlap.
    ordered = sorted(replacements, key=len, reverse=True)
    pattern = re.compile(
        "|".join(f"(?P<r{index}>{re.escape(value)})" for index, value in enumerate(ordered)),
        re.IGNORECASE,
    )
    aliases = [replacements[key] for key in ordered]
    if any(pattern.search(alias) for alias in aliases):
        raise ValueError("A replacement contains a value selected for masking.")
    return pattern, aliases


def redact(markup, title, rules):
    """Replace case-insensitive literals once, without touching markup or source data."""
    pattern, aliases = compile_rules(rules)
    if pattern is None:
        return markup, title, 0

    count, size = 0, len(markup)
    escaped_sizes = [len(html.escape(alias, quote=False)) for alias in aliases]

    def replace(match):
        nonlocal count, size
        count += 1
        index = int(match.lastgroup[1:])
        size += max(0, escaped_sizes[index] - len(match.group()))
        if size > MAX_BYTES:
            raise ValueError("The masked report is too large. Shorten its replacement values.")
        return aliases[index]

    parts = _TAG.split(markup)
    in_style = False
    for index, part in enumerate(parts):
        if index % 2:
            if part == "<style>":
                in_style = True
            elif part == "</style>":
                in_style = False
            continue
        if in_style:
            continue
        # Dynamic report values are escaped text. Decode entities before matching
        # so a path or name containing & or < is matched and escaped again.
        plain = html.unescape(part)
        changed = pattern.sub(replace, plain)
        if changed != plain:
            parts[index] = html.escape(changed, quote=False)
    return (
        "".join(parts),
        pattern.sub(lambda match: aliases[int(match.lastgroup[1:])], title),
        count,
    )
