"""Redaction of secrets in URLs and error text (Phase 1, task 1.9; CONNECTORS.md rule 5; ADR-14).

A connector still fetches the real URL. What it records (source_uri, dead letters, the DQ report)
goes through these functions first, so a token in a link or an error message is not stored.

Covered: user-info (user:password@), and query parameters whose name holds a sensitive word or is
one of a few short sensitive names, with "&" or ";" between parameters. Not covered: a secret in
the path itself (for example /token/abc123/). ADR-14 records that limit.
"""

from __future__ import annotations

import re
from urllib.parse import unquote_plus, urlencode, urlsplit, urlunsplit

# A parameter whose name contains one of these is redacted ("access_token", "x-api-key").
SENSITIVE_PARAMETERS = (
    "token",
    "key",
    "secret",
    "sig",
    "pass",
    "auth",
    "credential",
    "session",
)
# Short names redacted only on an exact match, so "postcode" and "country_code" are kept.
SENSITIVE_NAMES = frozenset({"code", "pwd", "jwt", "ticket"})
REDACTED = "REDACTED"
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s'\"<>]+")
# Everything up to the last "@" before the first "/" after the scheme is user-info. Cut on the raw
# text, so a password holding an unencoded "?" or "#" is not split into the query or fragment.
# A URL with no path and an "@" in its query loses its host in the shown text: safe, if odd.
_USERINFO = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*://)[^/]*@")


def _sensitive(name: str) -> bool:
    lowered = name.lower()
    return lowered in SENSITIVE_NAMES or any(word in lowered for word in SENSITIVE_PARAMETERS)


def _pairs(query: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for part in re.split(r"[&;]", query):
        if not part:
            continue
        name, _, value = part.partition("=")
        pairs.append((unquote_plus(name), unquote_plus(value)))
    return pairs


def redact_url(url: str) -> str:
    """The URL with any user-info and any sensitive query value replaced by REDACTED."""
    try:
        parts = urlsplit(_USERINFO.sub(r"\1", url))
    except ValueError:
        return "<unreadable URL>"
    netloc = parts.netloc.rsplit("@", 1)[-1]  # drops any user-info left
    pairs = [(name, REDACTED if _sensitive(name) else value) for name, value in _pairs(parts.query)]
    query = urlencode(pairs, safe="*")
    return urlunsplit((parts.scheme, netloc, parts.path, query, ""))


def redact_text(text: str) -> str:
    """The text with every URL in it redacted. Text without a URL comes back unchanged."""
    return _URL.sub(lambda match: redact_url(match.group(0)), text)
