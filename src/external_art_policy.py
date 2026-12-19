"""Pure external artwork URL policy shared by Cast and portal."""
from __future__ import annotations

import re
from urllib.parse import urlsplit


def canonical_external_art(url: object) -> str | None:
    """Only fixed image-CDN paths; strip all query strings and reject credentials."""
    if not isinstance(url, str) or len(url) > 2048:
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if (parts.scheme != "https" or not host or parts.netloc != host
                or parts.username or parts.password or parts.port is not None):
            return None
    except ValueError:
        return None
    if host == "i.ytimg.com":
        match = re.fullmatch(r"/vi/([A-Za-z0-9_-]{11})/(?:default|mqdefault|hqdefault|sddefault|maxresdefault|[0-3])\.jpg", parts.path)
        if match:
            return f"https://i.ytimg.com/vi/{match.group(1)}/hqdefault.jpg"
    if host == "image.tmdb.org":
        match = re.fullmatch(r"/t/p/(?:w185|w342|w500|w780|original)/([A-Za-z0-9_-]{1,160}\.jpg)", parts.path)
        if match:
            return f"https://image.tmdb.org/t/p/w500/{match.group(1)}"
    if host == "static.tvmaze.com" and re.fullmatch(
            r"/uploads/images/(?:medium_portrait|medium_landscape|original_untouched)/[0-9]{1,10}/[0-9]{1,12}\.jpg",
            parts.path):
        return f"https://static.tvmaze.com{parts.path}"
    if (re.fullmatch(r"is[0-9]{1,2}-ssl\.mzstatic\.com", host)
            and re.fullmatch(r"/image/thumb/[A-Za-z0-9._/-]{1,1800}\.(?:jpe?g|png|webp)", parts.path, re.I)
            and all(part not in {".", ".."} for part in parts.path.split("/"))):
        return f"https://{host}{parts.path}"
    return None
