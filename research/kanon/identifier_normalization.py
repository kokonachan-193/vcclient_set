"""KAS-3.68 identifier type detection, normalization and validation.

Only explicit identifiers are handled here: DOI, OpenAlex Work ID, arXiv ID and
provider-namespaced internal IDs.  Nothing in this module looks at titles,
authors or years, and nothing performs network access.

Every normalized identifier carries a namespaced key (``doi:...``,
``openalex:W...``, ``arxiv:...``, ``arxiv_base:...``,
``provider:<provider>:<id>``).  Keys of different namespaces never compare
equal, so a DOI string can never match an OpenAlex string by accident.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import unquote, urlsplit

IDENTIFIER_TYPES = ("doi", "openalex", "arxiv", "provider")

_DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")
_DOI_HOSTS = {"doi.org", "dx.doi.org", "www.doi.org"}
_DOI_PREFIX_RE = re.compile(r"^doi:\s*", re.IGNORECASE)
_TRAILING_PUNCT = ".,;:)]}'\""

_OPENALEX_WORK_RE = re.compile(r"^[Ww](\d{1,12})$")
_OPENALEX_HOSTS = {"openalex.org", "www.openalex.org", "api.openalex.org"}

_ARXIV_NEW_RE = re.compile(r"^(\d{4}\.\d{4,5})(v\d+)?$")
_ARXIV_OLD_RE = re.compile(r"^([a-z][a-z\-]*(?:\.[a-z]{2})?/\d{7})(v\d+)?$", re.IGNORECASE)
_ARXIV_HOSTS = {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}
_ARXIV_PREFIX_RE = re.compile(r"^arxiv:\s*", re.IGNORECASE)

_PROVIDER_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]*$")


class InvalidIdentifier(ValueError):
    """Raised when a value claimed to be an identifier cannot be validated."""

    def __init__(self, identifier_type: str, raw_value: object, reason: str):
        super().__init__(f"invalid {identifier_type}: {reason}: {raw_value!r}")
        self.identifier_type = identifier_type
        self.raw_value = raw_value
        self.reason = reason


@dataclass(frozen=True)
class NormalizedIdentifier:
    identifier_type: str
    normalized_value: str
    key: str
    raw_value: str
    extraction_rule: str
    base_key: Optional[str] = None  # arXiv only: arxiv_base:<id without version>
    warnings: tuple = field(default_factory=tuple)

    def keys(self) -> tuple:
        return (self.key,) if self.base_key is None else (self.key, self.base_key)


def _require_str(identifier_type: str, raw: object) -> str:
    if not isinstance(raw, str):
        raise InvalidIdentifier(identifier_type, raw, "not a string")
    value = raw.strip()
    if not value:
        raise InvalidIdentifier(identifier_type, raw, "empty")
    if any(ch.isspace() for ch in value):
        raise InvalidIdentifier(identifier_type, raw, "contains whitespace")
    return value


def _split_url(value: str):
    if not re.match(r"^https?://", value, re.IGNORECASE):
        return None
    parts = urlsplit(value)
    return parts.hostname.lower() if parts.hostname else "", unquote(parts.path), parts


# ---------------------------------------------------------------- DOI

def normalize_doi(raw: object) -> NormalizedIdentifier:
    value = _require_str("doi", raw)
    rule = "bare"
    url = _split_url(value)
    if url is not None:
        host, path, parts = url
        if host not in _DOI_HOSTS:
            raise InvalidIdentifier("doi", raw, f"URL host is not a DOI resolver: {host}")
        # Query strings and fragments are never adopted as part of an identifier.
        value = path.lstrip("/")
        rule = "doi_url_path" + ("_query_or_fragment_dropped" if (parts.query or parts.fragment) else "")
    elif _DOI_PREFIX_RE.match(value):
        value = _DOI_PREFIX_RE.sub("", value)
        rule = "doi_prefix"
    if not _DOI_RE.match(value):
        raise InvalidIdentifier("doi", raw, "does not match 10.<registrant>/<suffix>")
    normalized = value.lower()
    warnings = ()
    # Trailing punctuation can be a legitimate part of a DOI suffix, so it is
    # never removed automatically; it is flagged for human attention instead.
    if normalized[-1] in _TRAILING_PUNCT:
        warnings = ("trailing_punctuation_kept",)
    return NormalizedIdentifier("doi", normalized, f"doi:{normalized}", raw, rule, warnings=warnings)


# ---------------------------------------------------------------- OpenAlex

def normalize_openalex(raw: object) -> NormalizedIdentifier:
    value = _require_str("openalex", raw)
    rule = "bare"
    url = _split_url(value)
    if url is not None:
        host, path, _parts = url
        if host not in _OPENALEX_HOSTS:
            raise InvalidIdentifier("openalex", raw, f"URL host is not OpenAlex: {host}")
        segments = [s for s in path.split("/") if s]
        if host == "api.openalex.org":
            if len(segments) != 2 or segments[0].lower() != "works":
                raise InvalidIdentifier("openalex", raw, "not an OpenAlex works URL")
            value = segments[1]
        else:
            if len(segments) == 2 and segments[0].lower() == "works":
                segments = segments[1:]
            if len(segments) != 1:
                raise InvalidIdentifier("openalex", raw, "unexpected OpenAlex URL path")
            value = segments[0]
        rule = "openalex_url"
    elif value.lower().startswith("openalex:"):
        value = value.split(":", 1)[1]
        rule = "openalex_prefix"
    match = _OPENALEX_WORK_RE.match(value)
    if not match:
        raise InvalidIdentifier("openalex", raw, "not an OpenAlex Work ID (W<digits>)")
    normalized = "W" + match.group(1)
    return NormalizedIdentifier("openalex", normalized, f"openalex:{normalized}", raw, rule)


# ---------------------------------------------------------------- arXiv

def normalize_arxiv(raw: object) -> NormalizedIdentifier:
    value = _require_str("arxiv", raw)
    rule = "bare"
    url = _split_url(value)
    if url is not None:
        host, path, _parts = url
        if host not in _ARXIV_HOSTS:
            raise InvalidIdentifier("arxiv", raw, f"URL host is not arXiv: {host}")
        m = re.match(r"^/(abs|pdf)/(.+?)(\.pdf)?/?$", path)
        if not m:
            raise InvalidIdentifier("arxiv", raw, "not an arXiv /abs/ or /pdf/ URL")
        value = m.group(2)
        rule = f"arxiv_{m.group(1)}_url"
    elif _ARXIV_PREFIX_RE.match(value):
        value = _ARXIV_PREFIX_RE.sub("", value)
        rule = "arxiv_prefix"
    m = _ARXIV_NEW_RE.match(value)
    if m:
        base, version = m.group(1), m.group(2) or ""
    else:
        m = _ARXIV_OLD_RE.match(value)
        if not m:
            raise InvalidIdentifier("arxiv", raw, "not a recognised arXiv identifier")
        base, version = m.group(1).lower(), m.group(2) or ""
    normalized = base + version
    return NormalizedIdentifier(
        "arxiv", normalized, f"arxiv:{normalized}", raw, rule, base_key=f"arxiv_base:{base}"
    )


# ---------------------------------------------------------------- provider internal IDs

def normalize_provider_id(provider: str, raw: object) -> NormalizedIdentifier:
    if not isinstance(provider, str) or not _PROVIDER_NAME_RE.match(provider.strip().lower()):
        raise InvalidIdentifier("provider", raw, f"invalid provider name: {provider!r}")
    if isinstance(raw, int) and not isinstance(raw, bool):
        raw = str(raw)
    value = _require_str("provider", raw)
    name = provider.strip().lower()
    return NormalizedIdentifier("provider", f"{name}:{value}", f"provider:{name}:{value}", raw, "provider_namespace")


# ---------------------------------------------------------------- detection

def detect_from_url(raw: object) -> Optional[str]:
    """Return the identifier type implied by a URL's host, or None."""
    if not isinstance(raw, str):
        return None
    url = _split_url(raw.strip())
    if url is None:
        return None
    host, path, _ = url
    if host in _DOI_HOSTS:
        return "doi"
    if host in _OPENALEX_HOSTS:
        return "openalex"
    if host in _ARXIV_HOSTS and re.match(r"^/(abs|pdf)/", path):
        return "arxiv"
    return None


def detect_from_prefix(raw: object) -> Optional[str]:
    """Return the identifier type implied by an explicit ``doi:``/``openalex:``/``arxiv:`` prefix."""
    if not isinstance(raw, str):
        return None
    lowered = raw.strip().lower()
    for prefix, kind in (("doi:", "doi"), ("openalex:", "openalex"), ("arxiv:", "arxiv")):
        if lowered.startswith(prefix):
            return kind
    return None


def looks_like(raw: object) -> Optional[str]:
    """Loose shape detection used ONLY for the field inventory (never for matching)."""
    if not isinstance(raw, str):
        return None
    kind = detect_from_url(raw) or detect_from_prefix(raw)
    if kind:
        return kind
    value = raw.strip()
    if _DOI_RE.match(value):
        return "doi"
    if _OPENALEX_WORK_RE.match(value):
        return "openalex"
    if _ARXIV_NEW_RE.match(value):
        return "arxiv"
    return None


def normalize(identifier_type: str, raw: object, provider: Optional[str] = None) -> NormalizedIdentifier:
    if identifier_type == "doi":
        return normalize_doi(raw)
    if identifier_type == "openalex":
        return normalize_openalex(raw)
    if identifier_type == "arxiv":
        return normalize_arxiv(raw)
    if identifier_type == "provider":
        return normalize_provider_id(provider or "", raw)
    raise ValueError(f"unknown identifier type: {identifier_type}")
