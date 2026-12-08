"""Literal masking of client-report text, including the document title."""

import html
import re
from array import array
from io import StringIO
from unicodedata import combining, normalize

from fireblade.core.case_workspace import _text
from fireblade.core.client_report import MAX_BYTES

MASK = "***"
_TAG = re.compile(r"(<[^>]*>)")
_ASCII_RUN = re.compile(r"[\x00-\x7f]+")


def _canonical(value):
    """Canonical caseless equality, shared by rule validation and matching."""
    return normalize("NFD", normalize("NFD", value).casefold())


def _folded_text(value):
    if value.isascii():
        return value.casefold(), None
    # Map normalized cluster boundaries to the original text. A match may not
    # start or end inside the expansion of a character (or its combining
    # marks). Unmatched text is never normalized in the exported document.
    output = StringIO()
    boundaries = array("i", [0])
    at = 0
    while at < len(value):
        run = _ASCII_RUN.match(value, at)
        if run:
            end = run.end()
            if end < len(value) and combining(value[end]):
                end -= 1
            if end > at:
                output.write(value[at:end].casefold())
                boundaries.extend(range(at + 1, end + 1))
                at = end
                continue
        end = at + 1
        while end < len(value) and combining(value[end]):
            end += 1
        folded = _canonical(value[at:end])
        output.write(folded)
        boundaries.extend([-1] * (len(folded) - 1))
        boundaries.append(end)
        at = end
    return output.getvalue(), boundaries


class _LiteralMatch:
    def __init__(self, value, start, end, rule):
        self.value, self.start, self.end = value, start, end
        self.lastgroup = f"r{rule}"

    def span(self):
        return self.start, self.end

    def group(self):
        return self.value[self.start : self.end]


class _LiteralPattern:
    """Regex-like literal matcher over canonical text, returning original spans."""

    def __init__(self, keys):
        self.keys = keys
        self.pattern = re.compile(
            "|".join(f"(?P<r{index}>{re.escape(key)})" for index, key in enumerate(keys))
        )

    def finditer(self, value):
        folded, boundaries = _folded_text(value)
        if boundaries is None:
            for match in self.pattern.finditer(folded):
                yield _LiteralMatch(value, *match.span(), int(match.lastgroup[1:]))
            return
        at = 0
        while match := self.pattern.search(folded, at):
            start, end = match.span()
            if boundaries[start] < 0:
                at = start + 1
                continue
            rule = int(match.lastgroup[1:])
            if boundaries[end] < 0:
                # A longer alternative may end inside a cluster. Prefer the
                # longest whole-cluster literal at the same position instead.
                whole = next(
                    (
                        (index, start + len(key))
                        for index, key in enumerate(self.keys)
                        if start + len(key) <= len(folded)
                        and boundaries[start + len(key)] >= 0
                        and folded.startswith(key, start)
                    ),
                    None,
                )
                if whole is None:
                    at = start + 1
                    continue
                rule, end = whole
            yield _LiteralMatch(value, boundaries[start], boundaries[end], rule)
            at = end

    def search(self, value):
        return next(self.finditer(value), None)

    def sub(self, replacement, value):
        output = StringIO()
        previous = 0
        for match in self.finditer(value):
            start, end = match.span()
            output.write(value[previous:start])
            output.write(replacement(match) if callable(replacement) else replacement)
            previous = end
        output.write(value[previous:])
        return output.getvalue()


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
        key = _canonical(original)
        if key in seen:
            raise ValueError("Each value can only be masked once.")
        seen.add(key)
        replacements[key] = replacement or MASK
    if not replacements:
        return None, []

    # Prefer longer literals when selected values overlap.
    ordered = sorted(replacements, key=len, reverse=True)
    pattern = _LiteralPattern(ordered)
    aliases = [replacements[key] for key in ordered]
    if any(pattern.search(alias) for alias in aliases):
        raise ValueError("A replacement contains a value selected for masking.")
    return pattern, aliases


def redact(markup, title, rules):
    """Replace canonical caseless literals once; unmatched text and source data stay intact.

    These are selected text replacements, not a guarantee of universal anonymization.
    """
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
