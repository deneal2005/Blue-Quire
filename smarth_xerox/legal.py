"""Public operator disclosures and launch approval guard.

Only the operator supplies these facts after review; defaults never imply
legal approval. Render user-controlled environment text as escaped HTML.
"""
from __future__ import annotations

from datetime import date
from html import escape
from html.parser import HTMLParser
from pathlib import Path
import stat
import os
import re

from smarth_xerox import config

_REQUIRED = {
    "LEGAL_ENTITY": "SMX_LEGAL_ENTITY",
    "LEGAL_ADDRESS": "SMX_LEGAL_ADDRESS",
    "GRIEVANCE_CONTACT": "SMX_GRIEVANCE_CONTACT",
    "SUPPORT_EMAIL": "SMX_SUPPORT_EMAIL",
    "POLICY_EFFECTIVE_DATE": "SMX_POLICY_EFFECTIVE_DATE",
}
_EMAIL = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}$")
_PLACEHOLDER = re.compile(r"(?i)\b(?:todo|tbd|placeholder|example\.com|example\.test|your[- ](?:name|company|address|email)|not configured|not yet supplied)\b")


def _values() -> dict[str, str]:
    return {token: os.getenv(name, "").strip() for token, name in _REQUIRED.items()}


def _issues(values: dict[str, str]) -> list[str]:
    problems: list[str] = []
    for token, env in _REQUIRED.items():
        value = values[token]
        if not value or len(value) > 500 or _PLACEHOLDER.search(value) or any(ord(c) < 32 for c in value):
            problems.append(env)
    if values["SUPPORT_EMAIL"] and not _EMAIL.fullmatch(values["SUPPORT_EMAIL"]):
        problems.append("SMX_SUPPORT_EMAIL (valid email required)")
    if values["POLICY_EFFECTIVE_DATE"]:
        try:
            parsed = date.fromisoformat(values["POLICY_EFFECTIVE_DATE"])
            if parsed.isoformat() != values["POLICY_EFFECTIVE_DATE"] or parsed > date.today():
                raise ValueError("future or noncanonical date")
        except ValueError:
            problems.append("SMX_POLICY_EFFECTIVE_DATE (ISO YYYY-MM-DD, not future)")
    if os.getenv("SMX_POLICY_APPROVED", "").strip().lower() != "true":
        problems.append("SMX_POLICY_APPROVED=true after operator and legal review")
    return list(dict.fromkeys(problems))


class _PolicyMarkup(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ids: set[str] = set()
        self.reviewed_marker = False
        self.unsafe = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if "id" in attributes:
            self.ids.add(attributes["id"] or "")
        if attributes.get("data-policy-status") == "reviewed":
            self.reviewed_marker = True
        if tag in {"script", "iframe", "object", "embed", "form", "base"} or any(
                (key.lower().startswith("on") or key.lower() == "srcdoc") for key, _ in attrs):
            self.unsafe = True


def _approved_html() -> str:
    """Use a separately reviewed public policy file, not the shipped draft."""
    value = os.getenv("SMX_APPROVED_LEGAL_HTML", "").strip()
    if not value:
        raise ValueError("SMX_APPROVED_LEGAL_HTML must point to a separately reviewed final legal-policy.html.")
    path = Path(value)
    if not path.is_absolute() or path.name != "legal-policy.html":
        raise ValueError("SMX_APPROVED_LEGAL_HTML must be an absolute path ending in legal-policy.html.")
    try:
        mode = path.lstat().st_mode
        if not stat.S_ISREG(mode) or path.stat().st_size > 256 * 1024:
            raise ValueError("Approved legal-policy.html must be a regular, bounded HTML file, not a symlink.")
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise ValueError("Reviewed legal-policy.html cannot be read.") from error
    parser = _PolicyMarkup()
    parser.feed(text)
    parser.close()
    if not parser.reviewed_marker or parser.unsafe or not {"privacy", "terms", "refunds", "support"}.issubset(parser.ids):
        raise ValueError("Reviewed policy needs the reviewed marker, required section anchors, and static safe markup.")
    if any("{{" + key + "}}" not in text for key in (*_REQUIRED, "POLICY_STATUS")):
        raise ValueError("Reviewed policy must keep all required disclosure placeholders.")
    if any(marker in text.lower() for marker in (
            "india-first policy draft", "policy version</dt><dd>draft", "this draft is not effective",
            "draft for review", "not approved for live orders", "unresolved launch particulars")):
        raise ValueError("Installed legal-policy.html still contains known draft-only wording.")
    return text


def validate_legal_launch() -> None:
    """Block production until actual final reviewed copy and disclosures exist."""
    if config.ENV.lower() != "production":
        return
    problems = _issues(_values())
    if problems:
        raise ValueError("Production legal launch gate: configure " + "; ".join(problems) + ".")
    _approved_html()


def render_legal_html(html: bytes) -> bytes:
    """Render disclosure template safely, using a single nonrecursive replacement."""
    values = _values()
    draft = bool(_issues(values)) or config.ENV.lower() != "production"
    if config.ENV.lower() == "production":
        validate_legal_launch()
        text = _approved_html()
    else:
        text = html.decode("utf-8")
    values["POLICY_STATUS"] = (
        "Draft preview — not approved for live orders. Disclosures and final policy must be reviewed."
        if draft else "Operator approval recorded; confirm final launch policies and operational checks."
    )
    def replacement(match: re.Match[str]) -> str:
        key = match.group(1)
        value = values[key]
        return escape(value or "Not configured — operator must supply this before launch.", quote=True)

    pattern = r"\{\{(" + "|".join(re.escape(k) for k in values) + r")\}\}"
    return re.sub(pattern, replacement, text).encode("utf-8")
