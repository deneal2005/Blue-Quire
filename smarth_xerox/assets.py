"""Pages, scripts, styles and pictures, prepared once and kept in memory.

Every file a page asks for carries a short fingerprint of its content (`?v=`). A
browser or CDN can keep that address for a year, because a changed file gets a new
one. Pages themselves are always checked again, which costs an empty 304 answer.
"""
from __future__ import annotations

import hashlib
import re
from functools import lru_cache
from pathlib import Path

from . import config

STATIC = Path(__file__).resolve().parents[1] / "static"
HTML = "text/html; charset=utf-8"
PAGES = {
    "/": "index.html", "/admin": "workspace.html", "/signup": "workspace.html", "/reset": "workspace.html", "/track": "index.html",
    "/platform": "platform.html", "/pricing": "pricing.html", "/legal": "legal.html",
}
TYPES = {
    ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml; charset=utf-8",
    ".png": "image/png", ".webp": "image/webp", ".webmanifest": "application/manifest+json; charset=utf-8",
}
FILES = {f"/static/{path.name}": path for path in sorted(STATIC.iterdir()) if path.suffix in TYPES}
ROUTES = {*PAGES, *FILES}
_TEXT = (".css", ".js", ".webmanifest")
_REFERENCE = re.compile(rb"/static/[\w.-]+\.\w+")
FOREVER = "public, max-age=31536000, s-maxage=31536000, immutable"


def _fingerprint(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()[:12]


def _with_versions(content: bytes, own: str = "") -> bytes:
    def versioned(match):
        route = match[0].decode()
        return match[0] + b"?v=" + _file(route)[1].encode() if route in FILES and route != own else match[0]
    return _REFERENCE.sub(versioned, content)


@lru_cache(maxsize=None)
def _file(route: str) -> tuple[bytes, str]:
    path = FILES[route]
    content = path.read_bytes()
    if path.suffix in _TEXT:
        content = _with_versions(content, route)
    return content, _fingerprint(content)


def _squeeze(content: bytes, encoding: str, fast: bool) -> bytes:
    if encoding == "br":
        import brotli
        return brotli.compress(content, quality=4 if fast else 9)
    import gzip
    return gzip.compress(content, 5 if fast else 9, mtime=0)


# Only shared files are remembered. Answers with private data are squeezed each time.
_remembered = lru_cache(maxsize=64)(_squeeze)


def accepted_encoding(header: str) -> str:
    offered = {}
    for part in (header or "").lower().split(","):
        name, _, quality = part.partition(";")
        offered[name.strip()] = quality.replace(" ", "")
    return next((name for name in ("br", "gzip") if name in offered and not re.fullmatch(r"q=0(\.0*)?", offered[name])), "")


def compress(content: bytes, content_type: str, accept: str, fast: bool = False) -> tuple[bytes, dict[str, str]]:
    """Vercel compresses at its own edge, so this is for every other host."""
    if config.VERCEL or len(content) < 1024 or not re.match(r"text/|application/(json|manifest\+json)|image/svg", content_type):
        return content, {}
    encoding = accepted_encoding(accept)
    if not encoding:
        return content, {"Vary": "Accept-Encoding"}
    return (_squeeze if fast else _remembered)(content, encoding, fast), {"Vary": "Accept-Encoding", "Content-Encoding": encoding}


def load(route: str, query: str) -> tuple[bytes, str, dict[str, str]]:
    """Content, type and caching headers for a route in ROUTES."""
    if route in FILES:
        content, version = _file(route)
        # An older or newer server may answer during an update. Keep only an exact match for long.
        fixed = query == f"v={version}"
        return content, TYPES[FILES[route].suffix], {"ETag": f'"{version}"', "Cache-Control": FOREVER if fixed else "no-cache"}
    content = (STATIC / PAGES[route]).read_bytes()
    if route == "/legal":
        from .legal import render_legal_html
        content = render_legal_html(content)
    elif route == "/pricing":
        from .pricing_page import render_pricing_html
        content = render_pricing_html(content)
    content = _with_versions(content)
    return content, HTML, {"ETag": f'"{_fingerprint(content)}"', "Cache-Control": "no-cache"}
