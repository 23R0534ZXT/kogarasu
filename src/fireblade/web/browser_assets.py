"""Keep the browser shell and its CSS and JavaScript on the same revision."""

import re
from hashlib import sha256
from pathlib import Path

_LOCAL_ASSET = re.compile(
    r'\b(?P<attribute>href|src)="(?P<url>/?static/(?P<name>[\w.-]+\.(?:css|js)))"'
)


def version_browser_assets(page: str, static_directory: Path) -> str:
    """Use content hashes so a container revision can reuse the application version."""

    def versioned(match: re.Match[str]) -> str:
        try:
            content = (static_directory / match["name"]).read_bytes()
        except FileNotFoundError:
            return match[0]
        revision = sha256(content).hexdigest()[:16]
        return f'{match["attribute"]}="{match["url"]}?v={revision}"'

    return _LOCAL_ASSET.sub(versioned, page)
