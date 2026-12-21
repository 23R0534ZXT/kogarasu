"""Additional log payload schemas; all interpretations retain source text."""

import json
import re
from datetime import UTC, datetime
from decimal import ROUND_FLOOR, Decimal, InvalidOperation

MONTHS = {
    name: number
    for number, name in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1
    )
}


def utc_time(value, epoch=False):
    """Normalize only explicitly zoned dates/Unix epochs; never infer local time."""
    try:
        if epoch:
            from fireblade.core.linux_logs import timestamp

            number = Decimal(str(value))
            seconds = int(number.to_integral_value(rounding=ROUND_FLOOR))
            fraction = format(number - seconds, "f").partition(".")[2]
            base = timestamp(seconds)
            return base[:-6] + ("." + fraction.ljust(6, "0") if fraction else "") + "+00:00"
        value = str(value)
        # Common Log Format (nginx, Apache): the offset is written, so the instant is certain.
        clf = re.fullmatch(r"(\d{2}/[A-Za-z]{3}/\d{4}):(\d{2}:\d{2}:\d{2}) ([+-]\d{4})", value)
        if clf:
            # Month names are read from a table: strptime follows the machine's locale.
            day, month, year = clf[1].split("/")
            number = MONTHS.get(month.casefold())
            if number is None:
                return ""
            return (
                datetime.fromisoformat(
                    f"{year}-{number:02d}-{day}T{clf[2]}{clf[3][:3]}:{clf[3][3:]}"
                )
                .astimezone(UTC)
                .isoformat()
            )
        if not re.search(r"(?:Z|[+-]\d{2}:?\d{2})$", value):
            return ""
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            return ""
        result = parsed.astimezone(UTC)
        fraction = re.search(r"\d{2}:\d{2}:\d{2}[.,](\d+)", value)
        if fraction:
            return result.replace(microsecond=0).isoformat()[:-6] + "." + fraction[1] + "+00:00"
        return result.isoformat()
    except (InvalidOperation, ValueError, OverflowError):
        return ""


def audit_value(value):
    if value.startswith('"') and value.endswith('"'):
        return value[1:-1]
    if re.fullmatch(r"(?:[0-9a-fA-F]{2})+", value):
        return bytes.fromhex(value).decode("utf-8", "backslashreplace").replace("\0", " ␀ ")
    return value


def cef_fields(message):
    """Decode one CEF header; a pipe after an escaped backslash is a delimiter."""
    marker = re.search(r"(?:^|\s)CEF:(\d+)\|", message) if "CEF:" in message else None
    if not marker:
        return {}
    content = message[marker.start() :].lstrip()
    parts = []
    start = index = 0
    while index < len(content) and len(parts) < 7:
        if content[index] == "\\" and index + 1 < len(content):
            index += 2
            continue
        if content[index] == "|":
            parts.append(content[start:index])
            start = index + 1
        index += 1
    if len(parts) != 7:
        return {}

    def unescape(value, mapping):
        return re.sub(r"\\(.)", lambda match: mapping.get(match[1], match[0]), value)

    header = [unescape(value, {"|": "|", "\\": "\\"}) for value in parts]
    extension_text = content[start:]
    extension = {}
    matches = list(re.finditer(r"(?:^| )([A-Za-z][A-Za-z0-9]*)=", extension_text))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(extension_text)
        extension[match[1]] = unescape(
            extension_text[match.end() : end],
            {"=": "=", "n": "\n", "r": "\r", "\\": "\\"},
        )
    fields = {
        "Format": "CEF",
        "Champs": json.dumps({"header": header, "extension": extension}, ensure_ascii=False),
        "Événement": header[4],
        "Statut": header[6],
    }
    for key, target in [
        ("src", "Adresse source"),
        ("dst", "Adresse destination"),
        ("suser", "Utilisateur"),
        ("request", "Chemin"),
    ]:
        if key in extension:
            fields[target] = extension[key]
    return fields


def enrich(fields, text):
    fields = dict(fields)
    fmt = fields.get("Format", "")
    message = fields.get("Détail", text)
    if fmt == "Linux audit":
        pairs = json.loads(fields["Champs"])
        for key, target in [
            ("exe", "Chemin"),
            ("comm", "Processus"),
            ("name", "Chemin"),
            ("cwd", "Dossier"),
            ("proctitle", "Commande"),
        ]:
            if key in pairs:
                fields[target] = audit_value(pairs[key])
        fields["Horodatage UTC"] = utc_time(fields["Horodatage"], epoch=True)
        fields["Clé de corrélation"] = (
            fields.get("Hôte", "") + "|" + fields["Horodatage"] + ":" + fields["Événement"]
        )
    elif fmt == "Zeek TSV":
        fields["Horodatage UTC"] = utc_time(fields.get("Horodatage", ""), epoch=True)
    else:
        fields["Horodatage UTC"] = utc_time(fields.get("Horodatage", ""))
    if fields.get("Lecture") in ("Raw", "Declaration") or fmt in (
        "Zeek TSV",
        "W3C extended",
        "utmpdump",
        "utmp glibc LE",
        "lastlog glibc LE",
        "Linux acct_v3",
    ):
        return fields
    # A message can itself resemble a firewall, sudo, SSH, or CEF record.
    # Enrich its payload, not at the cost of replacing the enclosing native
    # journal sequence number, JSON object, audit correlation or field list.
    native = (
        dict(fields)
        if fmt in ("systemd journal", "Journal export", "JSON Lines", "Linux audit")
        else None
    )
    rfc5424 = dict(fields) if fmt == "Syslog RFC5424" else None
    ssh = (
        re.search(
            r"\b(Accepted|Failed) (\S+) for (invalid user )?(\S+) from (\S+) port (\d+)", message
        )
        if " for " in message and " from " in message
        else None
    )
    if ssh:
        fields.update(
            Utilisateur=ssh[4],
            **{
                "Adresse distante": ssh[5],
                "Port distant": ssh[6],
                "Événement": "SSH " + ssh[1],
                "Statut": ssh[1],
            },
        )
    if "TTY=" in message and "COMMAND=" in message:
        user, separator, payload = message.partition(":")
        parts = payload.split(";", 3)
        if separator and len(parts) == 4 and re.fullmatch(r"\S+", user.strip()):
            pairs = [part.strip().partition("=") for part in parts]
            if [part[0] for part in pairs] == ["TTY", "PWD", "USER", "COMMAND"] and all(
                part[1] for part in pairs
            ):
                fields.update(
                    Utilisateur=user.strip(),
                    Dossier=pairs[1][2],
                    Commande=pairs[3][2],
                    **{"Événement": "sudo", "Utilisateur cible": pairs[2][2]},
                )
    ufw = re.search(r"\[UFW ([^\]]+)\]", message)
    if ufw:
        pairs = dict(re.findall(r"\b([A-Z]+)=(\S*)", message))
        fields.update(Statut=ufw[1], **{"Événement": "UFW"})
        for key, target in [
            ("SRC", "Adresse source"),
            ("DST", "Adresse destination"),
            ("SPT", "Port source"),
            ("DPT", "Port destination"),
            ("PROTO", "Protocole"),
        ]:
            fields[target] = pairs.get(key, "")
        fields["Champs"] = json.dumps(pairs, ensure_ascii=False)
    fields.update(cef_fields(message))
    if native is not None:
        fields.update(native)
    if rfc5424 is not None and (
        fields["Champs"] != rfc5424["Champs"] or fields["Événement"] != rfc5424["Événement"]
    ):
        # Payload-derived event identifiers and extension fields do not make
        # the enclosing RFC5424 message ID/structured data disappear.
        original = json.loads(rfc5424["Champs"])
        original["message_id"] = rfc5424["Événement"]
        if fields["Champs"] != rfc5424["Champs"]:
            original.update(json.loads(fields["Champs"]))
        fields["Champs"] = json.dumps(original, ensure_ascii=False, separators=(",", ":"))
    return fields


def rfc5424_body(value):
    """Split structured data and MSG without treating escaped brackets as ends."""
    if value == "-":
        return "-", ""
    if value.startswith("- "):
        return "-", value[2:]
    if not value.startswith("["):
        return None
    quoted = escaped = False
    for index, char in enumerate(value):
        if escaped:
            escaped = False
            continue
        if char == "\\" and quoted:
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif char == "]" and not quoted:
            end = index + 1
            if end == len(value):
                return value, ""
            if value[end] == "[":
                continue
            if value[end] == " ":
                return value[:end], value[end + 1 :]
            return None
    return None
