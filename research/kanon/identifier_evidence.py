"""KAS-3.68 evidence extraction: JSONL reading with per-record hashes,
explicit identifier extraction, field inventory and provider-metadata
supplementation with full provenance.

Safety rules implemented here:
* Only explicit identifier fields, explicit ``doi:``/``openalex:``/``arxiv:``
  prefixes and resolver URLs (doi.org / openalex.org / arxiv.org) are used.
* Relation fields (references, related works, citations, ...) are never used:
  they hold identifiers of *other* works.
* Nested structures other than an ``ids``-style container are only
  inventoried, never used for matching.
* A provider record is linked to a target record only when the target
  explicitly carries that provider record's own identity key.  Supplemented
  identifiers are never used to link further records (no propagation).
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from .identifier_normalization import (
    InvalidIdentifier,
    NormalizedIdentifier,
    detect_from_prefix,
    detect_from_url,
    looks_like,
    normalize,
)

OBSERVATION_FORMAT = "kanon-identifier-observation-v1"
REJECTED_FORMAT = "kanon-rejected-identifier-v1"
EVIDENCE_FORMAT = "kanon-identifier-evidence-v1"

# Field names (case-insensitive, last path segment) that explicitly hold an identifier.
FIELD_TYPE_MAP = {
    "doi": "doi",
    "doi_url": "doi",
    "openalex": "openalex",
    "openalex_id": "openalex",
    "openalex_work_id": "openalex",
    "arxiv": "arxiv",
    "arxiv_id": "arxiv",
}
# Containers whose direct children are identifiers of the record itself.
ID_CONTAINERS = {"ids", "identifiers", "external_ids", "externalids"}
# Fields that hold identifiers of OTHER works. Never used for matching.
RELATION_FIELDS = {
    "referenced_works", "related_works", "reference", "references", "relation",
    "relations", "cited_by", "citations", "cites", "is_referenced_by",
    "references_count", "cited_by_api_url", "counts_by_year",
}
# Field holding the provider's own identity for each provider's raw records.
PROVIDER_IDENTITY_FIELDS = {
    "openalex": ("id", "openalex"),
    "crossref": ("DOI", "doi"),
    "arxiv": ("id", "arxiv"),
}
KNOWN_PROVIDERS = tuple(PROVIDER_IDENTITY_FIELDS)
RECORD_ID_FIELDS = ("candidate_id", "profile_id", "record_id", "id")
RECORD_IDENTITY_FIELDS = ("work_identity", "profile_identity", "identity", "openalex_id", "doi")
PROVIDER_FIELDS = ("provider", "source_provider", "discovery_provider")


class InputError(RuntimeError):
    """Conservative failure: corrupt input, hash mismatch, unusable provenance."""


# ---------------------------------------------------------------- hashing / IO

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(Path(path).read_bytes())


def write_bytes_and_hash(path: Path, data: bytes) -> dict:
    """Write bytes, then hash what is actually on disk (never the in-memory text)."""
    path = Path(path)
    path.write_bytes(data)
    stored = path.read_bytes()
    return {"bytes": len(stored), "sha256": sha256_bytes(stored)}


def dumps_jsonl(rows: Iterable[dict]) -> bytes:
    text = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)
    return text.encode("utf-8")


def dumps_json(obj: dict) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


@dataclass
class SourceRecord:
    source_file: str
    index: int          # 0-based record index (non-blank lines)
    line_number: int    # 1-based physical line number
    sha256: str         # SHA-256 of the line's bytes, without the line terminator
    obj: dict


def read_jsonl(path: Path, label: str, max_records: Optional[int] = None) -> Tuple[List[SourceRecord], List[dict]]:
    """Read a JSONL file from bytes. Returns (records, problems).

    Lines that are not valid JSON objects are reported as problems, never
    silently dropped.  Record hashes are computed over the raw line bytes with
    ``\\r\\n`` / ``\\n`` terminators removed so that they are stable on Windows.
    """
    path = Path(path)
    data = path.read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    records: List[SourceRecord] = []
    problems: List[dict] = []
    index = 0
    for line_number, line in enumerate(data.split(b"\n"), start=1):
        if line.endswith(b"\r"):
            line = line[:-1]
        if not line.strip():
            continue
        if max_records is not None and index >= max_records:
            break
        try:
            obj = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            problems.append({"source_file": label, "line_number": line_number, "reason": f"invalid_json: {exc}"})
            index += 1
            continue
        if not isinstance(obj, dict):
            problems.append({"source_file": label, "line_number": line_number, "reason": "not_a_json_object"})
            index += 1
            continue
        records.append(SourceRecord(label, index, line_number, sha256_bytes(line), obj))
        index += 1
    return records, problems


# ---------------------------------------------------------------- record helpers

def first_scalar(obj: dict, names: Iterable[str]) -> Tuple[Optional[str], Optional[str]]:
    for name in names:
        value = obj.get(name)
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
            return name, str(value).strip()
    return None, None


def get_path(obj: dict, dotted: str):
    current = obj
    for part in dotted.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


# ---------------------------------------------------------------- extraction

@dataclass
class Observation:
    identifier: NormalizedIdentifier
    source_field: str
    extraction_method: str
    value_origin: str = "record"   # "record" | "provider_metadata"
    extra: dict = field(default_factory=dict)


@dataclass
class ExtractionResult:
    observations: List[Observation]
    rejected: List[dict]


def _classify_field(name: str) -> Optional[str]:
    return FIELD_TYPE_MAP.get(name.lower())


def _try(kind: str, value, provider: Optional[str], field_path: str, method: str,
         out: ExtractionResult) -> None:
    try:
        ident = normalize(kind, value, provider)
    except InvalidIdentifier as exc:
        out.rejected.append({
            "identifier_type": kind, "raw_value": value if isinstance(value, (str, int, float)) else repr(value),
            "source_field": field_path, "extraction_method": method, "reason": exc.reason,
        })
        return
    out.observations.append(Observation(ident, field_path, method))


def extract_identifiers(obj: dict, provider: Optional[str] = None,
                        extra_fields: Optional[Dict[str, str]] = None) -> ExtractionResult:
    """Extract explicit identifiers belonging to the record itself.

    ``extra_fields`` maps a dotted field path to an identifier type and lets the
    operator declare schema-specific fields explicitly (``--identifier-field``).
    """
    out = ExtractionResult([], [])
    provider = provider.lower() if isinstance(provider, str) else None

    def handle_scalar(name: str, path: str, value) -> None:
        kind = _classify_field(name)
        if kind is not None:
            if isinstance(value, list):
                for i, item in enumerate(value):
                    _try(kind, item, provider, f"{path}[{i}]", "direct_field", out)
            elif value is not None and value != "":
                _try(kind, value, provider, path, "direct_field", out)
            return
        if not isinstance(value, str):
            return
        prefixed = detect_from_prefix(value)
        if prefixed:
            _try(prefixed, value, provider, path, "explicit_prefix", out)
            return
        url_kind = detect_from_url(value)
        if url_kind:
            _try(url_kind, value, provider, path, "resolver_url", out)

    for name, value in obj.items():
        lname = name.lower()
        if lname in RELATION_FIELDS:
            continue
        if lname in ID_CONTAINERS and isinstance(value, dict):
            for child, child_value in value.items():
                handle_scalar(child, f"{name}.{child}", child_value)
            continue
        if isinstance(value, dict):
            continue  # nested structures are inventoried, not used for matching
        if isinstance(value, list) and _classify_field(name) is None:
            continue
        handle_scalar(name, name, value)

    # Provider record's own identity field (e.g. OpenAlex "id", arXiv "id").
    if provider in PROVIDER_IDENTITY_FIELDS:
        field_name, kind = PROVIDER_IDENTITY_FIELDS[provider]
        already = {o.source_field for o in out.observations} | {r["source_field"] for r in out.rejected}
        if field_name in obj and field_name not in already:
            _try(kind, obj[field_name], provider, field_name, "provider_identity_field", out)

    for dotted, kind in (extra_fields or {}).items():
        value = get_path(obj, dotted)
        if value is None:
            continue
        if any(o.source_field == dotted for o in out.observations):
            continue
        if isinstance(value, list):
            for i, item in enumerate(value):
                _try(kind, item, provider, f"{dotted}[{i}]", "declared_field", out)
        else:
            _try(kind, value, provider, dotted, "declared_field", out)

    # De-duplicate identical keys from different fields while keeping all fields.
    merged: Dict[str, Observation] = {}
    for o in out.observations:
        if o.identifier.key in merged:
            merged[o.identifier.key].extra.setdefault("also_in_fields", []).append(o.source_field)
        else:
            merged[o.identifier.key] = o
    out.observations = list(merged.values())
    return out


# ---------------------------------------------------------------- inventory

def _location_scanned(path: str) -> Tuple[bool, Optional[str]]:
    segments = path.split(".")
    top = segments[0].replace("[]", "").lower()
    if top in RELATION_FIELDS:
        return False, "relation_field_holds_other_works"
    if len(segments) == 1:
        if "[]" in path:
            return (_classify_field(top) is not None,
                    None if _classify_field(top) else "list_field_not_an_identifier_field")
        if _classify_field(top):
            return True, None
        return True, "only_prefixed_or_resolver_url_values_used; declare with --identifier-field to use bare values"
    if top in ID_CONTAINERS and len(segments) == 2 and "[]" not in path:
        return True, None
    return False, "nested_field_not_used; declare with --identifier-field if it identifies this record"


def inventory_fields(records: Iterable[SourceRecord], max_depth: int = 4) -> dict:
    """Walk every field (including nested/relation fields) and count identifier-shaped values.

    This is diagnostic only: it explains where identifiers live, including
    places deliberately not used for matching.
    """
    present: Counter = Counter()
    shapes: Dict[str, Counter] = defaultdict(Counter)

    def walk(value, path: str, depth: int, seen: set) -> None:
        if path:
            seen.add(path)
        if depth > max_depth:
            return
        if isinstance(value, dict):
            for k, v in value.items():
                walk(v, f"{path}.{k}" if path else k, depth + 1, seen)
        elif isinstance(value, list):
            for item in value[:200]:
                walk(item, f"{path}[]", depth + 1, seen)
        else:
            kind = looks_like(value)
            if kind:
                shapes[path][kind] += 1

    for rec in records:
        seen: set = set()
        walk(rec.obj, "", 0, seen)
        for p in seen:
            present[p] += 1
    result = {}
    for path in sorted(present):
        top = path.split(".")[0].split("[")[0].lower()
        entry = {"records_with_field": present[path]}
        if shapes.get(path):
            entry["identifier_shaped_values"] = dict(sorted(shapes[path].items()))
            scanned, reason = _location_scanned(path)
            entry["location_scanned_for_matching"] = scanned
            if reason:
                entry["note"] = reason
        result[path] = entry
    return result


# ---------------------------------------------------------------- provider metadata

@dataclass
class ProviderFile:
    provider: str
    provider_source: str        # "declared" | "filename"
    path: Path
    label: str
    sha256: str
    records: List[SourceRecord]
    problems: List[dict]
    provenance_status: str      # "verified_by_report" | "self_hashed"


def parse_provider_arg(arg: str) -> Tuple[str, str, Path]:
    """``openalex=path`` (declared) or ``path`` with a known provider filename prefix."""
    if "=" in arg and not Path(arg).exists():
        provider, path = arg.split("=", 1)
        provider = provider.strip().lower()
        if not provider:
            raise InputError(f"empty provider name in --provider-metadata {arg!r}")
        return provider, "declared", Path(path)
    path = Path(arg)
    name = path.name.lower()
    parent = path.parent.name.lower()
    for provider in KNOWN_PROVIDERS:
        if name.startswith(provider) or parent.startswith(provider):
            return provider, "filename", path
    raise InputError(
        f"cannot determine provider for {arg!r}; pass it explicitly as <provider>=<path>"
    )


def provider_identity(rec: SourceRecord, provider: str) -> Optional[NormalizedIdentifier]:
    if provider not in PROVIDER_IDENTITY_FIELDS:
        return None
    field_name, kind = PROVIDER_IDENTITY_FIELDS[provider]
    if field_name not in rec.obj:
        return None
    try:
        return normalize(kind, rec.obj[field_name])
    except InvalidIdentifier:
        return None


@dataclass
class ProviderLink:
    provider_file: ProviderFile
    record: SourceRecord
    identity: NormalizedIdentifier
    identifiers: List[Observation]


def build_provider_index(files: List[ProviderFile]) -> Tuple[Dict[str, List[ProviderLink]], List[dict]]:
    """Index provider records by their own identity key."""
    index: Dict[str, List[ProviderLink]] = defaultdict(list)
    rejected: List[dict] = []
    for pf in files:
        for rec in pf.records:
            ident = provider_identity(rec, pf.provider)
            extraction = extract_identifiers(rec.obj, pf.provider)
            for r in extraction.rejected:
                rejected.append({**r, "source_file": pf.label, "source_record_index": rec.index,
                                 "source_record_sha256": rec.sha256, "source_provider": pf.provider})
            if ident is None:
                rejected.append({
                    "identifier_type": PROVIDER_IDENTITY_FIELDS.get(pf.provider, ("", "provider"))[1],
                    "raw_value": None, "source_field": PROVIDER_IDENTITY_FIELDS.get(pf.provider, ("?",))[0],
                    "extraction_method": "provider_identity_field",
                    "reason": "provider_record_identity_missing_or_invalid",
                    "source_file": pf.label, "source_record_index": rec.index,
                    "source_record_sha256": rec.sha256, "source_provider": pf.provider,
                })
                continue
            index[ident.key].append(ProviderLink(pf, rec, ident, extraction.observations))
    return index, rejected
