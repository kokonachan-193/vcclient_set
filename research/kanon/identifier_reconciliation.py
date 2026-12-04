"""KAS-3.68 identifier reconciliation: audit, explicit-identifier matching,
provider-metadata supplementation with provenance, human review CSV and
review application.

Usage (Windows CMD)::

    python -m kanon.identifier_reconciliation ^
      --profile-report data\\japanese-bibliographic-profile\\bibliographic-profile-report.json ^
      --candidates data\\fulltext-discovery\\fulltext-candidates.jsonl ^
      --discovery-report data\\fulltext-discovery\\fulltext-discovery-report.json ^
      --out data\\identifier-reconciliation

    python -m kanon.identifier_reconciliation apply ^
      --manifest data\\identifier-reconciliation\\identifier-reconciliation-manifest.json ^
      --reviews data\\identifier-reconciliation\\identifier-review.csv ^
      --out data\\identifier-reconciliation-reviewed

This module never accesses the network, never edits its inputs, never decides
that two records are the same work, and never authorises fetching or training.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from . import __version__
from .identifier_evidence import (
    EVIDENCE_FORMAT,
    OBSERVATION_FORMAT,
    PROVIDER_FIELDS,
    RECORD_ID_FIELDS,
    RECORD_IDENTITY_FIELDS,
    REJECTED_FORMAT,
    InputError,
    Observation,
    ProviderFile,
    SourceRecord,
    build_provider_index,
    dumps_json,
    dumps_jsonl,
    extract_identifiers,
    first_scalar,
    inventory_fields,
    parse_provider_arg,
    read_jsonl,
    sha256_bytes,
    sha256_file,
    write_bytes_and_hash,
)
from .identifier_normalization import IDENTIFIER_TYPES

MANIFEST_FORMAT = "kanon-identifier-reconciliation-manifest-v1"
AUDIT_FORMAT = "kanon-identifier-audit-report-v1"
MATRIX_FORMAT = "kanon-identifier-match-v1"
TEMPLATE_REPORT_FORMAT = "kanon-identifier-review-template-report-v1"
DECISION_FORMAT = "kanon-identifier-review-decision-v1"
APPLY_REPORT_FORMAT = "kanon-identifier-review-apply-report-v1"

STATUSES = (
    "exact_match", "multiple_exact_matches", "arxiv_version_family_match",
    "identifier_conflict", "no_identifier_match", "invalid_identifier",
    "insufficient_provenance",
)
REVIEWABLE_STATUSES = (
    "exact_match", "multiple_exact_matches", "arxiv_version_family_match",
    "identifier_conflict", "insufficient_provenance",
)
DECISIONS = ("confirm_same_work", "reject_match", "hold", "request_more_evidence")
REVIEW_COLUMNS = [
    "review_id", "profile_candidate_id", "profile_identity", "fulltext_candidate_id",
    "fulltext_work_identity", "identifier_type", "normalized_identifier", "profile_source",
    "candidate_source", "match_status", "evidence_source_file", "evidence_source_record",
    "decision", "reviewer", "reviewed_on", "evidence_url", "notes",
]
REVIEWER_COLUMNS = ("decision", "reviewer", "reviewed_on", "evidence_url", "notes")
IMMUTABLE_REVIEW_COLUMNS = [c for c in REVIEW_COLUMNS if c not in REVIEWER_COLUMNS]

SAFETY_FLAGS = {
    "network_accessed": False,
    "fetch_authorized": False,
    "training_eligible": False,
    "rights_review_status": "pending",
    "privacy_review_status": "pending",
}

OUTPUT_FILES = {
    "audit": "identifier-audit-report.json",
    "observations": "identifier-observations.jsonl",
    "matrix": "identifier-match-matrix.jsonl",
    "ledger": "identifier-evidence-ledger.jsonl",
    "review_csv": "identifier-review.csv",
    "template_report": "identifier-review-template-report.json",
    "manifest": "identifier-reconciliation-manifest.json",
    "rejected": "rejected-identifiers.jsonl",
}

_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
_COUNT_KEYS = ("records", "record_count", "count", "rows", "row_count", "line_count", "n_records")
_PATH_SUFFIXES = ("_path", "_file", "_filename", "_jsonl")


# ====================================================================== report verification

def _load_json_object(path: Path, label: str) -> dict:
    try:
        obj = json.loads(Path(path).read_bytes().decode("utf-8-sig"))
    except FileNotFoundError:
        raise InputError(f"{label} not found: {path}")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InputError(f"{label} is not valid JSON: {path}: {exc}")
    if not isinstance(obj, dict):
        raise InputError(f"{label} must be a JSON object: {path}")
    return obj


def report_format(report: dict) -> Dict[str, Optional[str]]:
    return {k: (str(report[k]) if k in report else None) for k in ("format", "schema", "version")}


def find_file_entries(report: dict) -> List[dict]:
    """Find {path, sha256, count, pointer} entries for .jsonl files anywhere in a report."""
    entries: List[dict] = []

    def walk(node, pointer: str) -> None:
        if isinstance(node, list):
            for i, item in enumerate(node):
                walk(item, f"{pointer}/{i}")
            return
        if not isinstance(node, dict):
            return
        jsonl_keys = [k for k, v in node.items() if isinstance(v, str) and v.lower().endswith(".jsonl")]
        for key in jsonl_keys:
            base = key
            for suffix in _PATH_SUFFIXES:
                if base.endswith(suffix):
                    base = base[: -len(suffix)]
            sha = None
            count = None
            for cand in (f"{base}_sha256", f"{key}_sha256"):
                if isinstance(node.get(cand), str) and _HEX64.match(node[cand]):
                    sha = node[cand].lower()
            for cand in (f"{base}_count", f"{base}_records", f"{base}_record_count"):
                if isinstance(node.get(cand), int):
                    count = node[cand]
            if len(jsonl_keys) == 1:
                if sha is None:
                    shas = [v for k, v in node.items() if "sha256" in k.lower() and isinstance(v, str) and _HEX64.match(v)]
                    if len(shas) == 1:
                        sha = shas[0].lower()
                if count is None:
                    for ck in _COUNT_KEYS:
                        if isinstance(node.get(ck), int) and not isinstance(node.get(ck), bool):
                            count = node[ck]
                            break
            entries.append({"path": node[key], "sha256": sha, "count": count, "pointer": f"{pointer}/{key}"})
        for k, v in node.items():
            walk(v, f"{pointer}/{k}")

    walk(report, "")
    return entries


def _basename(p: str) -> str:
    return re.split(r"[\\/]", p)[-1].lower()


def verify_against_report(data_path: Path, report: dict, report_label: str,
                          record_count: int, count_comparable: bool) -> dict:
    actual_sha = sha256_file(data_path)
    matches = [e for e in find_file_entries(report) if _basename(e["path"]) == data_path.name.lower()]
    result = {"report": report_label, "actual_sha256": actual_sha, "actual_records": record_count}
    if not matches:
        result["status"] = "no_report_entry"
        return result
    shas = {e["sha256"] for e in matches if e["sha256"]}
    counts = {e["count"] for e in matches if e["count"] is not None}
    if len(shas) > 1 or len(counts) > 1:
        raise InputError(f"{report_label} has conflicting entries for {data_path.name}: {matches}")
    expected_sha = next(iter(shas), None)
    expected_count = next(iter(counts), None)
    result.update({"expected_sha256": expected_sha, "expected_records": expected_count,
                   "pointer": matches[0]["pointer"]})
    if expected_sha and expected_sha != actual_sha:
        raise InputError(
            f"SHA-256 mismatch for {data_path} against {report_label}: expected {expected_sha}, actual {actual_sha}")
    if expected_count is not None and count_comparable and expected_count != record_count:
        raise InputError(
            f"record count mismatch for {data_path} against {report_label}: expected {expected_count}, actual {record_count}")
    if expected_sha:
        result["status"] = "verified"
    else:
        result["status"] = "count_only" if expected_count is not None else "listed_without_hash"
    return result


def resolve_from_report(report: dict, report_path: Path, preferred_name: str) -> Path:
    entries = find_file_entries(report)
    named = [e for e in entries if _basename(e["path"]) == preferred_name.lower()]
    chosen = named or (entries if len({_basename(e["path"]) for e in entries}) == 1 else [])
    if not chosen:
        raise InputError(
            f"cannot locate {preferred_name} from {report_path}; pass the JSONL path explicitly")
    raw = chosen[0]["path"].replace("\\", "/")
    for candidate in (report_path.parent / raw, Path(raw), report_path.parent / _basename(raw)):
        if candidate.is_file():
            return candidate
    raise InputError(f"{raw} listed in {report_path} does not exist")


# ====================================================================== target records

@dataclass
class TargetRecord:
    side: str                     # "profile" | "candidate"
    rec: SourceRecord
    record_id: str
    record_id_field: Optional[str]
    identity: Optional[str]
    provider: Optional[str]
    original: List[Observation]
    supplemented: List[Tuple[Observation, dict]] = field(default_factory=list)
    rejected: List[dict] = field(default_factory=list)
    conflicts: Dict[str, List[str]] = field(default_factory=dict)

    def keys(self, include_unverified: bool = True) -> Dict[str, List[str]]:
        """key -> list of evidence origins ('record' | 'provider_verified' | 'provider_unverified')."""
        out: Dict[str, List[str]] = defaultdict(list)
        for o in self.original:
            for k in o.identifier.keys():
                out[k].append("record")
        for o, link in self.supplemented:
            origin = "provider_verified" if link["provenance_status"] == "verified_by_report" else "provider_unverified"
            if origin == "provider_unverified" and not include_unverified:
                continue
            for k in o.identifier.keys():
                out[k].append(origin)
        return out


def load_targets(records: List[SourceRecord], side: str, id_field: Optional[str],
                 extra_fields: Dict[str, str]) -> List[TargetRecord]:
    targets = []
    for rec in records:
        if id_field:
            value = rec.obj.get(id_field)
            fid, rid = (id_field, str(value).strip()) if value not in (None, "") else (None, None)
        else:
            fid, rid = first_scalar(rec.obj, RECORD_ID_FIELDS)
        _, identity = first_scalar(rec.obj, RECORD_IDENTITY_FIELDS)
        _, provider = first_scalar(rec.obj, PROVIDER_FIELDS)
        extraction = extract_identifiers(rec.obj, provider, extra_fields)
        t = TargetRecord(side, rec, rid or f"record-index:{rec.index}", fid, identity, provider,
                         extraction.observations)
        t.rejected = [{**r, "source_file": rec.source_file, "source_record_index": rec.index,
                       "source_record_sha256": rec.sha256, "side": side, "record_id": t.record_id}
                      for r in extraction.rejected]
        targets.append(t)
    return targets


def _comparable_values(obs: List[Observation], kind: str) -> set:
    if kind == "arxiv":
        return {o.identifier.base_key for o in obs if o.identifier.identifier_type == "arxiv"}
    return {o.identifier.key for o in obs if o.identifier.identifier_type == kind}


def detect_record_conflicts(t: TargetRecord) -> None:
    all_obs = t.original + [o for o, _ in t.supplemented]
    for kind in ("doi", "openalex", "arxiv"):
        values = _comparable_values(all_obs, kind)
        if len(values) > 1:
            t.conflicts[kind] = sorted(values)


def supplement(targets: List[TargetRecord], provider_index: Dict[str, list]) -> List[dict]:
    """Attach provider-metadata identifiers to targets linked by an explicit identity key."""
    events = []
    for t in targets:
        own_keys = {o.identifier.key for o in t.original}
        for key in sorted(own_keys):
            for link in provider_index.get(key, []):
                pf = link.provider_file
                link_info = {
                    "source_provider": pf.provider,
                    "source_file": pf.label,
                    "source_record_index": link.record.index,
                    "source_line_number": link.record.line_number,
                    "source_record_sha256": link.record.sha256,
                    "source_file_sha256": pf.sha256,
                    "provenance_status": pf.provenance_status,
                    "linked_by": "explicit_provider_record_identity",
                    "link_key": key,
                }
                for o in link.identifiers:
                    if o.identifier.key in own_keys:
                        continue
                    t.supplemented.append((o, link_info))
                    events.append({"side": t.side, "record_id": t.record_id, "key": o.identifier.key, **link_info})
    return events


# ====================================================================== matching

def _evidence_id(t: TargetRecord, key: str, origin: str, source: str) -> str:
    return "ev-" + sha256_bytes(f"{t.side}|{t.rec.index}|{key}|{origin}|{source}".encode("utf-8"))[:16]


def build_ledger(targets: List[TargetRecord]) -> Tuple[List[dict], Dict[Tuple[str, int, str], List[str]]]:
    rows, by_key = [], defaultdict(list)
    for t in targets:
        for o in t.original:
            eid = _evidence_id(t, o.identifier.key, "record", f"{t.rec.source_file}#{t.rec.index}")
            rows.append({
                "format": EVIDENCE_FORMAT, "evidence_id": eid, "side": t.side, "record_id": t.record_id,
                "identifier_type": o.identifier.identifier_type, "normalized_value": o.identifier.normalized_value,
                "key": o.identifier.key, "base_key": o.identifier.base_key, "raw_value": o.identifier.raw_value,
                "value_origin": "record", "source_file": t.rec.source_file,
                "source_record_index": t.rec.index, "source_line_number": t.rec.line_number,
                "source_record_sha256": t.rec.sha256, "source_field": o.source_field,
                "also_in_fields": o.extra.get("also_in_fields", []),
                "extraction_method": o.identifier.extraction_rule + "/" + o.extraction_method,
                "warnings": list(o.identifier.warnings),
                "human_confirmation_required": True, "review_status": "unreviewed",
            })
            for k in o.identifier.keys():
                by_key[(t.side, t.rec.index, k)].append(eid)
        for o, link in t.supplemented:
            eid = _evidence_id(t, o.identifier.key, "provider_metadata",
                               f"{link['source_file']}#{link['source_record_index']}")
            rows.append({
                "format": EVIDENCE_FORMAT, "evidence_id": eid, "side": t.side, "record_id": t.record_id,
                "identifier_type": o.identifier.identifier_type, "normalized_value": o.identifier.normalized_value,
                "key": o.identifier.key, "base_key": o.identifier.base_key, "raw_value": o.identifier.raw_value,
                "value_origin": "provider_metadata", **link, "source_field": o.source_field,
                "extraction_method": o.identifier.extraction_rule + "/" + o.extraction_method,
                "warnings": list(o.identifier.warnings),
                "human_confirmation_required": True, "review_status": "unreviewed",
            })
            for k in o.identifier.keys():
                by_key[(t.side, t.rec.index, k)].append(eid)
    return rows, by_key


def _side_summary(t: Optional[TargetRecord]) -> Optional[dict]:
    if t is None:
        return None
    return {"record_id": t.record_id, "record_id_field": t.record_id_field, "identity": t.identity,
            "provider": t.provider, "source_file": t.rec.source_file, "source_record_index": t.rec.index,
            "source_record_sha256": t.rec.sha256}


def _well_founded(origins: List[str]) -> bool:
    """A key is well-founded when it comes from the record itself or from report-verified provider data."""
    return bool({"record", "provider_verified"} & set(origins))


def match(profiles: List[TargetRecord], candidates: List[TargetRecord],
          evidence_by_key: Dict) -> List[dict]:
    cand_index: Dict[str, List[int]] = defaultdict(list)
    for ci, c in enumerate(candidates):
        for k in c.keys():
            cand_index[k].append(ci)

    pairs: Dict[Tuple[int, int], dict] = {}
    for pi, p in enumerate(profiles):
        pkeys = p.keys()
        for k in pkeys:
            for ci in cand_index.get(k, []):
                pair = pairs.setdefault((pi, ci), {"exact": set(), "family": set()})
                (pair["family"] if k.startswith("arxiv_base:") else pair["exact"]).add(k)

    exact_per_profile = Counter(pi for (pi, _), v in pairs.items() if v["exact"])
    exact_per_candidate = Counter(ci for (_, ci), v in pairs.items() if v["exact"])

    rows = []
    for (pi, ci), v in sorted(pairs.items()):
        p, c = profiles[pi], candidates[ci]
        pkeys, ckeys = p.keys(), c.keys()
        reasons = []
        conflicting = []
        p_obs = p.original + [o for o, _ in p.supplemented]
        c_obs = c.original + [o for o, _ in c.supplemented]
        for kind in ("doi", "openalex", "arxiv"):
            pv, cv = _comparable_values(p_obs, kind), _comparable_values(c_obs, kind)
            if pv and cv and not (pv & cv):
                conflicting.append(kind)
        if p.conflicts or c.conflicts:
            reasons.append("record_has_multiple_values_of_one_identifier_type")
        if v["exact"]:
            if conflicting or p.conflicts or c.conflicts:
                status = "identifier_conflict"
            elif not any(_well_founded(pkeys[k]) and _well_founded(ckeys[k]) for k in v["exact"]):
                status = "insufficient_provenance"
                reasons.append("match_relies_on_provider_metadata_not_verified_by_a_report")
            elif exact_per_profile[pi] > 1 or exact_per_candidate[ci] > 1:
                status = "multiple_exact_matches"
            else:
                status = "exact_match"
            shared = sorted(v["exact"])
        else:
            status = "identifier_conflict" if (conflicting or p.conflicts or c.conflicts) else "arxiv_version_family_match"
            shared = sorted(v["family"])
        if conflicting:
            reasons.append("conflicting_types:" + ",".join(conflicting))
        evidence = sorted({e for k in shared for e in evidence_by_key.get(("profile", p.rec.index, k), [])}
                          | {e for k in shared for e in evidence_by_key.get(("candidate", c.rec.index, k), [])})
        rows.append({
            "format": MATRIX_FORMAT, "match_status": status,
            "profile": _side_summary(p), "candidate": _side_summary(c),
            "shared_keys": shared, "arxiv_family_keys": sorted(v["family"]),
            "conflicting_identifier_types": conflicting,
            "record_conflicts": {"profile": p.conflicts, "candidate": c.conflicts},
            "evidence_ids": evidence, "reasons": reasons,
            "automatic_confirmation": False,
        })

    paired_p = {pi for pi, _ in pairs}
    paired_c = {ci for _, ci in pairs}
    for side, items, paired in (("profile", profiles, paired_p), ("candidate", candidates, paired_c)):
        for i, t in enumerate(items):
            if i in paired:
                continue
            if t.original or t.supplemented:
                status, reason = "no_identifier_match", "identifiers_present_but_no_counterpart"
            elif t.rejected:
                status, reason = "invalid_identifier", "only_invalid_identifiers_found"
            else:
                status, reason = "no_identifier_match", "no_identifiers_found"
            rows.append({
                "format": MATRIX_FORMAT, "match_status": status,
                "profile": _side_summary(t) if side == "profile" else None,
                "candidate": _side_summary(t) if side == "candidate" else None,
                "shared_keys": [], "arxiv_family_keys": [], "conflicting_identifier_types": [],
                "record_conflicts": {side: t.conflicts}, "evidence_ids": [], "reasons": [reason],
                "automatic_confirmation": False,
            })
    for n, row in enumerate(rows):
        p = row["profile"] or {}
        c = row["candidate"] or {}
        row["row_id"] = "mx-" + sha256_bytes(
            f"{p.get('source_record_index')}|{c.get('source_record_index')}|{row['match_status']}".encode())[:16]
    return rows


# ====================================================================== review CSV

def _source_of(t: dict) -> str:
    return f"{t['source_file']}#{t['source_record_index']}"


def build_review_rows(matrix: List[dict], ledger: List[dict]) -> List[dict]:
    ledger_by_id = {r["evidence_id"]: r for r in ledger}
    rows = []
    for m in matrix:
        if m["match_status"] not in REVIEWABLE_STATUSES:
            continue
        p, c = m["profile"], m["candidate"]
        ev = [ledger_by_id[e] for e in m["evidence_ids"] if e in ledger_by_id]
        rows.append({
            "review_id": "rv-" + sha256_bytes(f"{p['source_record_index']}|{c['source_record_index']}".encode())[:16],
            "profile_candidate_id": p["record_id"],
            "profile_identity": p["identity"] or "",
            "fulltext_candidate_id": c["record_id"],
            "fulltext_work_identity": c["identity"] or "",
            "identifier_type": " | ".join(sorted({k.split(":", 1)[0] for k in m["shared_keys"]})),
            "normalized_identifier": " | ".join(m["shared_keys"]),
            "profile_source": _source_of(p),
            "candidate_source": _source_of(c),
            "match_status": m["match_status"],
            "evidence_source_file": " | ".join(sorted({e["source_file"] for e in ev})),
            "evidence_source_record": " | ".join(sorted({f"ledger:{e['evidence_id']}" for e in ev})),
            "decision": "", "reviewer": "", "reviewed_on": "", "evidence_url": "", "notes": "",
        })
    return sorted(rows, key=lambda r: r["review_id"])


def csv_bytes(rows: List[dict]) -> bytes:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=REVIEW_COLUMNS, lineterminator="\r\n")
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    # UTF-8 with BOM so that Excel on Windows opens Japanese text correctly.
    return b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")


# ====================================================================== audit

def _type_counts(targets: List[TargetRecord]) -> dict:
    out = {}
    for kind in IDENTIFIER_TYPES:
        recs_orig = sum(1 for t in targets if any(o.identifier.identifier_type == kind for o in t.original))
        recs_any = sum(1 for t in targets if any(o.identifier.identifier_type == kind
                                                 for o in t.original + [s for s, _ in t.supplemented]))
        distinct = {o.identifier.key for t in targets for o in t.original if o.identifier.identifier_type == kind}
        out[kind] = {"records_with_original": recs_orig, "records_with_original_or_supplemented": recs_any,
                     "distinct_original_values": len(distinct)}
    return out


def _run_like_values(records: List[SourceRecord]) -> dict:
    found: Dict[str, Counter] = defaultdict(Counter)
    for r in records:
        for k, v in r.obj.items():
            if ("run" in k.lower() or k.lower() in ("query", "search_query", "discovery_plan")) \
                    and isinstance(v, (str, int)) and not isinstance(v, bool):
                found[k][str(v)] += 1
    return {k: {"distinct": len(c), "top": dict(c.most_common(10))} for k, c in sorted(found.items())}


def diagnose(profiles: List[TargetRecord], candidates: List[TargetRecord]) -> dict:
    namespaces = {}
    pk = {k for t in profiles for k in t.keys()}
    ck = {k for t in candidates for k in t.keys()}
    for ns in ("doi", "openalex", "arxiv", "arxiv_base", "provider"):
        a = {k for k in pk if k.split(":", 1)[0] == ns}
        b = {k for k in ck if k.split(":", 1)[0] == ns}
        namespaces[ns] = {"profile_distinct": len(a), "candidate_distinct": len(b), "shared": len(a & b)}
    cand_types = {o.identifier.identifier_type for t in candidates for o in t.original + [s for s, _ in t.supplemented]}
    no_shared_type = [t.record_id for t in profiles
                      if not ({o.identifier.identifier_type for o in t.original + [s for s, _ in t.supplemented]} & cand_types)]
    findings = []
    if not (pk & ck):
        findings.append("no explicit identifier key is shared between profiles and candidates")
    if no_shared_type:
        findings.append(f"{len(no_shared_type)} profile(s) carry no identifier type that any candidate carries")
    pr, cr = _run_like_values([t.rec for t in profiles]), _run_like_values([t.rec for t in candidates])
    shared_run_fields = set(pr) & set(cr)
    for f in sorted(shared_run_fields):
        if not (set(pr[f]["top"]) & set(cr[f]["top"])):
            findings.append(f"field '{f}' has no common value between profiles and candidates "
                            f"(possibly different discovery runs)")
    return {
        "namespace_overlap": namespaces,
        "profiles_without_shared_identifier_type": no_shared_type,
        "profile_run_like_fields": pr,
        "candidate_run_like_fields": cr,
        "findings": findings,
        "note": "These are observations to explain the match count; they do not establish identity.",
    }


# ====================================================================== run

def _git_commit() -> Optional[str]:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parent,
                             capture_output=True, text=True, timeout=10)
        if out.returncode != 0:
            return None
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _prepare_out_dir(out: Path, forbidden: Sequence[Path]) -> None:
    out_r = out.resolve()
    for f in forbidden:
        if f.resolve().parent == out_r:
            raise InputError(f"output directory {out} contains an input file ({f.name}); choose a new directory")
    if out.exists():
        if not out.is_dir():
            raise InputError(f"output path exists and is not a directory: {out}")
        if any(out.iterdir()):
            raise InputError(f"output directory is not empty: {out}; existing outputs are never overwritten")
    else:
        out.mkdir(parents=True)


def _rel(path: Path, base: Path) -> str:
    try:
        return Path(path).resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return Path(path).as_posix()


def _parse_identifier_fields(values: Sequence[str]) -> Dict[str, str]:
    out = {}
    for v in values or []:
        if "=" not in v:
            raise InputError(f"--identifier-field must be <type>=<dotted.path>: {v!r}")
        kind, path = v.split("=", 1)
        if kind not in ("doi", "openalex", "arxiv"):
            raise InputError(f"--identifier-field type must be doi, openalex or arxiv: {v!r}")
        out[path.strip()] = kind
    return out


def run_audit(args: argparse.Namespace) -> dict:
    strict_violations: List[str] = []
    warnings: List[str] = []

    profile_report_path = Path(args.profile_report)
    profile_report = _load_json_object(profile_report_path, "profile report")
    profiles_path = Path(args.profiles) if args.profiles else resolve_from_report(
        profile_report, profile_report_path, "bibliographic-profiles.jsonl")
    candidates_path = Path(args.candidates)
    discovery_report_path = Path(args.discovery_report) if args.discovery_report else None
    discovery_report = (_load_json_object(discovery_report_path, "discovery report")
                        if discovery_report_path else None)
    for p in (profiles_path, candidates_path):
        if not p.is_file():
            raise InputError(f"input not found: {p}")

    provider_specs = [parse_provider_arg(a) for a in (args.provider_metadata or [])]
    provider_reports = [(Path(p), _load_json_object(Path(p), "provider metadata report"))
                        for p in (args.provider_report or [])]
    extra_fields = _parse_identifier_fields(args.identifier_field)

    input_paths = [profile_report_path, profiles_path, candidates_path] + \
        ([discovery_report_path] if discovery_report_path else []) + \
        [p for _, _, p in provider_specs] + [p for p, _ in provider_reports]
    input_hashes_before = {str(p): sha256_file(p) for p in input_paths}

    out = Path(args.out)
    _prepare_out_dir(out, input_paths)

    try:
        return _run_audit_inner(args, out, profile_report_path, profile_report, profiles_path,
                                candidates_path, discovery_report_path, discovery_report,
                                provider_specs, provider_reports, extra_fields, input_paths,
                                input_hashes_before, strict_violations, warnings)
    except Exception:
        # Never leave a half-written output directory that looks complete.
        for name in OUTPUT_FILES.values():
            p = out / name
            if p.exists():
                p.unlink()
        raise


def _run_audit_inner(args, out, profile_report_path, profile_report, profiles_path, candidates_path,
                     discovery_report_path, discovery_report, provider_specs, provider_reports,
                     extra_fields, input_paths, input_hashes_before, strict_violations, warnings) -> dict:
    max_records = args.max_records
    count_comparable = max_records is None

    # -------- read inputs
    profile_records, profile_problems = read_jsonl(profiles_path, profiles_path.name, max_records)
    candidate_records, candidate_problems = read_jsonl(candidates_path, candidates_path.name, max_records)
    n_prof = len(profile_records) + len(profile_problems)
    n_cand = len(candidate_records) + len(candidate_problems)

    verifications = {
        "profiles": verify_against_report(profiles_path, profile_report, profile_report_path.name,
                                          n_prof, count_comparable),
        "candidates": (verify_against_report(candidates_path, discovery_report, discovery_report_path.name,
                                             n_cand, count_comparable)
                       if discovery_report is not None else {"status": "no_report_given",
                                                             "actual_sha256": sha256_file(candidates_path)}),
    }
    for name, v in verifications.items():
        if v["status"] != "verified":
            msg = f"{name} file hash not verified by a report (status={v['status']})"
            warnings.append(msg)
            strict_violations.append(msg)
    for label, rep in (("profile report", profile_report), ("discovery report", discovery_report)):
        if rep is not None and not any(report_format(rep).values()):
            msg = f"{label} has no format/schema/version field"
            warnings.append(msg)
            strict_violations.append(msg)
    for prob in profile_problems + candidate_problems:
        strict_violations.append(f"invalid JSONL line: {prob}")

    # -------- provider metadata
    provider_files: List[ProviderFile] = []
    for provider, provider_source, path in provider_specs:
        if not path.is_file():
            raise InputError(f"provider metadata not found: {path}")
        records, problems = read_jsonl(path, f"{provider}:{path.as_posix()}", max_records)
        status = "self_hashed"
        verification = None
        for rp, rep in provider_reports:
            v = verify_against_report(path, rep, rp.name, len(records) + len(problems), count_comparable)
            if v["status"] == "verified":
                status, verification = "verified_by_report", v
                break
        if status != "verified_by_report":
            msg = f"provider metadata {path} is not verified by any --provider-report"
            warnings.append(msg)
            strict_violations.append(msg)
        if provider_source == "filename":
            warnings.append(f"provider for {path} inferred from its file name as '{provider}'")
        for prob in problems:
            strict_violations.append(f"invalid provider JSONL line: {prob}")
        provider_files.append(ProviderFile(provider, provider_source, path, f"{provider}:{path.as_posix()}",
                                           sha256_file(path), records, problems, status))
    provider_index, provider_rejected = build_provider_index(provider_files)

    # -------- targets
    profiles = load_targets(profile_records, "profile", args.profile_id_field, extra_fields)
    candidates = load_targets(candidate_records, "candidate", args.candidate_id_field, extra_fields)
    supplement_events = supplement(profiles + candidates, provider_index) if provider_files else []
    for t in profiles + candidates:
        detect_record_conflicts(t)

    for side, items in (("profile", profiles), ("candidate", candidates)):
        ids = Counter(t.record_id for t in items)
        missing = sum(1 for t in items if t.record_id_field is None)
        dups = {k: v for k, v in ids.items() if v > 1}
        if missing:
            strict_violations.append(f"{missing} {side} record(s) have no record id field")
        if dups:
            strict_violations.append(f"{side} record ids are duplicated: {sorted(dups)[:10]}")

    if args.strict and strict_violations:
        raise InputError("strict mode violations:\n  - " + "\n  - ".join(strict_violations))

    # -------- outputs
    ledger, evidence_by_key = build_ledger(profiles + candidates)
    matrix = match(profiles, candidates, evidence_by_key)
    review_rows = build_review_rows(matrix, ledger)

    observations = []
    for t in profiles + candidates:
        for o in t.original:
            observations.append({
                "format": OBSERVATION_FORMAT, "identifier_type": o.identifier.identifier_type,
                "normalized_value": o.identifier.normalized_value, "key": o.identifier.key,
                "raw_value": o.identifier.raw_value, "side": t.side, "record_id": t.record_id,
                "source_file": t.rec.source_file, "source_record_index": t.rec.index,
                "source_record_identity": t.identity, "source_provider": t.provider,
                "source_field": o.source_field, "extraction_method": o.extraction_method,
                "extraction_rule": o.identifier.extraction_rule, "source_record_sha256": t.rec.sha256,
                "confidence": "explicit", "value_origin": "record", "review_status": "unreviewed",
            })
    for pf in provider_files:
        for rec in pf.records:
            for o in extract_identifiers(rec.obj, pf.provider).observations:
                observations.append({
                    "format": OBSERVATION_FORMAT, "identifier_type": o.identifier.identifier_type,
                    "normalized_value": o.identifier.normalized_value, "key": o.identifier.key,
                    "raw_value": o.identifier.raw_value, "side": "provider_metadata", "record_id": None,
                    "source_file": pf.label, "source_record_index": rec.index,
                    "source_record_identity": None, "source_provider": pf.provider,
                    "source_field": o.source_field, "extraction_method": o.extraction_method,
                    "extraction_rule": o.identifier.extraction_rule, "source_record_sha256": rec.sha256,
                    "confidence": "explicit", "value_origin": "provider_metadata",
                    "provenance_status": pf.provenance_status, "review_status": "unreviewed",
                })

    rejected = [{"format": REJECTED_FORMAT, **r} for t in profiles + candidates for r in t.rejected]
    rejected += [{"format": REJECTED_FORMAT, **r} for r in provider_rejected]
    rejected += [{"format": REJECTED_FORMAT, "identifier_type": None, "reason": p["reason"],
                  "source_file": p["source_file"], "line_number": p["line_number"], "quarantined_line": True}
                 for p in profile_problems + candidate_problems + [x for pf in provider_files for x in pf.problems]]

    status_counts = Counter(m["match_status"] for m in matrix)
    audit = {
        "format": AUDIT_FORMAT,
        "inputs": {
            "profiles": {"file": profiles_path.name, "records": len(profile_records),
                         "invalid_lines": len(profile_problems), "verification": verifications["profiles"],
                         "report_format": report_format(profile_report)},
            "candidates": {"file": candidates_path.name, "records": len(candidate_records),
                           "invalid_lines": len(candidate_problems), "verification": verifications["candidates"],
                           "report_format": report_format(discovery_report) if discovery_report else None},
            "provider_metadata": [{"provider": pf.provider, "provider_source": pf.provider_source,
                                   "file": pf.label, "records": len(pf.records), "invalid_lines": len(pf.problems),
                                   "sha256": pf.sha256, "provenance_status": pf.provenance_status}
                                  for pf in provider_files],
            "max_records": max_records,
        },
        "identifier_counts": {"profiles": _type_counts(profiles), "candidates": _type_counts(candidates)},
        "records_with_no_identifier": {
            "profiles": sum(1 for t in profiles if not t.original),
            "candidates": sum(1 for t in candidates if not t.original)},
        "records_with_identifier_conflicts": {
            "profiles": sum(1 for t in profiles if t.conflicts),
            "candidates": sum(1 for t in candidates if t.conflicts)},
        "rejected_identifier_count": len(rejected),
        "rejected_reasons": dict(Counter(r.get("reason") for r in rejected)),
        "supplemented_identifier_count": len(supplement_events),
        "match_status_counts": {s: status_counts.get(s, 0) for s in STATUSES},
        "pairs": sum(1 for m in matrix if m["profile"] and m["candidate"]),
        "review_rows": len(review_rows),
        "field_inventory": {
            "profiles": inventory_fields(profile_records),
            "candidates": inventory_fields(candidate_records),
            "provider_metadata": {pf.label: inventory_fields(pf.records) for pf in provider_files},
        },
        "diagnosis": diagnose(profiles, candidates),
        "warnings": warnings,
        **SAFETY_FLAGS,
    }

    outputs = {}
    outputs[OUTPUT_FILES["observations"]] = (write_bytes_and_hash(out / OUTPUT_FILES["observations"], dumps_jsonl(observations)), len(observations))
    outputs[OUTPUT_FILES["matrix"]] = (write_bytes_and_hash(out / OUTPUT_FILES["matrix"], dumps_jsonl(matrix)), len(matrix))
    outputs[OUTPUT_FILES["ledger"]] = (write_bytes_and_hash(out / OUTPUT_FILES["ledger"], dumps_jsonl(ledger)), len(ledger))
    outputs[OUTPUT_FILES["rejected"]] = (write_bytes_and_hash(out / OUTPUT_FILES["rejected"], dumps_jsonl(rejected)), len(rejected))
    outputs[OUTPUT_FILES["review_csv"]] = (write_bytes_and_hash(out / OUTPUT_FILES["review_csv"], csv_bytes(review_rows)), len(review_rows))
    template_report = {
        "format": TEMPLATE_REPORT_FORMAT,
        "review_csv": OUTPUT_FILES["review_csv"],
        "review_csv_sha256": outputs[OUTPUT_FILES["review_csv"]][0]["sha256"],
        "review_csv_encoding": "utf-8-sig",
        "columns": REVIEW_COLUMNS,
        "reviewer_columns": list(REVIEWER_COLUMNS),
        "allowed_decisions": list(DECISIONS),
        "rows": [{c: r[c] for c in IMMUTABLE_REVIEW_COLUMNS} for r in review_rows],
        "matrix_sha256": outputs[OUTPUT_FILES["matrix"]][0]["sha256"],
        "ledger_sha256": outputs[OUTPUT_FILES["ledger"]][0]["sha256"],
        **SAFETY_FLAGS,
    }
    outputs[OUTPUT_FILES["template_report"]] = (write_bytes_and_hash(out / OUTPUT_FILES["template_report"], dumps_json(template_report)), len(review_rows))
    outputs[OUTPUT_FILES["audit"]] = (write_bytes_and_hash(out / OUTPUT_FILES["audit"], dumps_json(audit)), None)

    # Inputs must be unchanged after processing.
    for p in input_paths:
        if sha256_file(p) != input_hashes_before[str(p)]:
            raise InputError(f"input file changed during processing: {p}")

    cwd = Path.cwd()
    manifest = {
        "format": MANIFEST_FORMAT,
        "kas_phase": "KAS-3.68",
        "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "application_version": __version__,
        "git_commit": _git_commit(),
        "cli_args": list(args._argv) if hasattr(args, "_argv") else None,
        "settings": {"strict": args.strict, "max_records": max_records,
                     "identifier_fields": extra_fields, "profile_id_field": args.profile_id_field,
                     "candidate_id_field": args.candidate_id_field},
        "inputs": [{"path": _rel(p, cwd), "bytes": p.stat().st_size, "sha256": input_hashes_before[str(p)],
                    "records": (len(profile_records) if p == profiles_path else
                                len(candidate_records) if p == candidates_path else
                                next((len(pf.records) for pf in provider_files if pf.path == p), None))}
                   for p in input_paths],
        "outputs": [{"path": name, "bytes": meta["bytes"], "sha256": meta["sha256"], "records": n}
                    for name, (meta, n) in sorted(outputs.items())],
        "identifier_counts": audit["identifier_counts"],
        "match_status_counts": audit["match_status_counts"],
        "provider_observation_counts": dict(Counter(o["source_provider"] for o in observations
                                                    if o["value_origin"] == "provider_metadata")),
        "human_review_rows": len(review_rows),
        "fetch_authorized_count": 0,
        "training_eligible_count": 0,
        **SAFETY_FLAGS,
    }
    write_bytes_and_hash(out / OUTPUT_FILES["manifest"], dumps_json(manifest))
    return manifest


# ====================================================================== apply reviews

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def run_apply(args: argparse.Namespace) -> dict:
    manifest_path = Path(args.manifest)
    manifest = _load_json_object(manifest_path, "manifest")
    if manifest.get("format") != MANIFEST_FORMAT:
        raise InputError(f"unexpected manifest format: {manifest.get('format')!r}")
    base = manifest_path.parent
    outputs = {o["path"]: o for o in manifest.get("outputs", [])}
    for name in (OUTPUT_FILES["matrix"], OUTPUT_FILES["ledger"], OUTPUT_FILES["template_report"]):
        entry = outputs.get(name)
        if entry is None:
            raise InputError(f"manifest does not list {name}")
        if not (base / name).is_file() or sha256_file(base / name) != entry["sha256"]:
            raise InputError(f"{name} does not match the manifest hash")
    template = _load_json_object(base / OUTPUT_FILES["template_report"], "review template report")
    ledger_ids = {json.loads(l)["evidence_id"]
                  for l in (base / OUTPUT_FILES["ledger"]).read_bytes().decode("utf-8").splitlines() if l.strip()}

    reviews_path = Path(args.reviews)
    raw = reviews_path.read_bytes()
    reviews_sha = sha256_bytes(raw)
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
    header = reader.fieldnames or []
    errors: List[str] = []
    missing_cols = [c for c in REVIEW_COLUMNS if c not in header]
    if missing_cols:
        raise InputError(f"review CSV is missing columns: {missing_cols}")
    rows = list(reader)

    template_rows = {r["review_id"]: r for r in template["rows"]}
    seen = Counter(r["review_id"] for r in rows)
    dup = sorted(k for k, v in seen.items() if v > 1)
    unknown = sorted(set(seen) - set(template_rows))
    absent = sorted(set(template_rows) - set(seen))
    if dup or unknown or absent:
        raise InputError(f"review CSV does not correspond to the manifest: duplicated={dup[:5]} "
                         f"unknown={unknown[:5]} missing={absent[:5]}")

    out = Path(args.out)
    if out.resolve() == base.resolve():
        raise InputError("apply output directory must differ from the reconciliation output directory")

    decisions, skipped = [], 0
    for line_no, r in enumerate(rows, start=2):
        rid = r["review_id"]
        tpl = template_rows[rid]
        changed = [c for c in IMMUTABLE_REVIEW_COLUMNS if (r.get(c) or "") != (tpl.get(c) or "")]
        if changed:
            errors.append(f"line {line_no} ({rid}): machine-generated columns were edited: {changed}")
            continue
        vals = {c: (r.get(c) or "").strip() for c in REVIEWER_COLUMNS}
        if not any(vals.values()):
            skipped += 1
            continue
        d = vals["decision"]
        if not d:
            errors.append(f"line {line_no} ({rid}): review fields filled but decision is empty")
            continue
        if d not in DECISIONS:
            errors.append(f"line {line_no} ({rid}): unknown decision {d!r}")
            continue
        if not vals["reviewer"]:
            errors.append(f"line {line_no} ({rid}): reviewer is required")
        if not _DATE_RE.match(vals["reviewed_on"]):
            errors.append(f"line {line_no} ({rid}): reviewed_on must be an ISO date YYYY-MM-DD")
        else:
            try:
                datetime.strptime(vals["reviewed_on"], "%Y-%m-%d")
            except ValueError:
                errors.append(f"line {line_no} ({rid}): reviewed_on is not a valid date")
        ev = vals["evidence_url"]
        if ev:
            if ev.startswith("ledger:"):
                if ev[len("ledger:"):] not in ledger_ids:
                    errors.append(f"line {line_no} ({rid}): evidence reference {ev} is not in the ledger")
            elif not re.match(r"^https?://\S+$", ev):
                errors.append(f"line {line_no} ({rid}): evidence_url must be http(s)://... or ledger:<evidence_id>")
        if d == "confirm_same_work" and not ev:
            errors.append(f"line {line_no} ({rid}): confirm_same_work requires evidence_url "
                          f"(an http(s) URL or ledger:<evidence_id>)")
        decisions.append({
            "format": DECISION_FORMAT, "review_id": rid,
            **{c: tpl[c] for c in IMMUTABLE_REVIEW_COLUMNS if c != "review_id"},
            "decision": d, "reviewer": vals["reviewer"], "reviewed_on": vals["reviewed_on"],
            "evidence_url": ev, "notes": vals["notes"],
            "resolved": d in ("confirm_same_work", "reject_match"),
            **SAFETY_FLAGS,
        })
    if errors:
        raise InputError("review CSV rejected:\n  - " + "\n  - ".join(errors))

    _prepare_out_dir(out, [manifest_path, reviews_path])
    dec_meta = write_bytes_and_hash(out / "identifier-review-decisions.jsonl", dumps_jsonl(decisions))
    report = {
        "format": APPLY_REPORT_FORMAT,
        "kas_phase": "KAS-3.68",
        "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "application_version": __version__,
        "manifest": {"path": manifest_path.as_posix(), "sha256": sha256_file(manifest_path)},
        "reviews": {"path": reviews_path.as_posix(), "sha256": reviews_sha, "rows": len(rows)},
        "skipped_unedited_rows": skipped,
        "decision_counts": dict(Counter(d["decision"] for d in decisions)),
        "outputs": [{"path": "identifier-review-decisions.jsonl", **dec_meta, "records": len(decisions)}],
        "fetch_authorized_count": 0,
        "training_eligible_count": 0,
        **SAFETY_FLAGS,
    }
    write_bytes_and_hash(out / "identifier-review-apply-report.json", dumps_json(report))
    return report


# ====================================================================== CLI

def _audit_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="kanon-reconcile-identifiers",
                                description="KAS-3.68 identifier audit and explicit-identifier reconciliation "
                                            "(offline; never fetches, never authorises training).")
    p.add_argument("--profile-report", required=True, help="bibliographic-profile-report.json (KAS-3.64)")
    p.add_argument("--profiles", help="bibliographic-profiles.jsonl (default: located via --profile-report)")
    p.add_argument("--candidates", required=True, help="fulltext-candidates.jsonl")
    p.add_argument("--discovery-report", help="fulltext-discovery-report.json")
    p.add_argument("--provider-metadata", action="append", default=[],
                   help="raw provider JSONL; repeatable; '<provider>=<path>' or a path whose name starts "
                        "with openalex/crossref/arxiv")
    p.add_argument("--provider-report", action="append", default=[],
                   help="discovery run report listing provider metadata files with SHA-256; repeatable")
    p.add_argument("--identifier-field", action="append", default=[],
                   help="declare a schema field: '<doi|openalex|arxiv>=<dotted.path>'; repeatable")
    p.add_argument("--profile-id-field", help="record id field of profiles (default: auto)")
    p.add_argument("--candidate-id-field", help="record id field of candidates (default: auto)")
    p.add_argument("--out", required=True, help="new or empty output directory")
    p.add_argument("--strict", action="store_true", help="exit non-zero on invalid input or missing provenance")
    p.add_argument("--max-records", type=int, help="read at most N records per file (testing)")
    return p


def _apply_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="kanon-reconcile-identifiers apply",
                                description="Validate a reviewed identifier-review.csv and store decisions "
                                            "in a separate file (inputs are never modified).")
    p.add_argument("--manifest", required=True)
    p.add_argument("--reviews", required=True)
    p.add_argument("--out", required=True, help="new or empty output directory")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if argv and argv[0] == "apply":
            args = _apply_parser().parse_args(argv[1:])
            report = run_apply(args)
            print(json.dumps({"decisions": report["decision_counts"],
                              "skipped_unedited_rows": report["skipped_unedited_rows"]}, ensure_ascii=False))
            return 0
        if argv and argv[0] == "audit":
            argv = argv[1:]
        args = _audit_parser().parse_args(argv)
        args._argv = argv
        if args.max_records is not None and args.max_records < 1:
            raise InputError("--max-records must be >= 1")
        manifest = run_audit(args)
        counts = manifest["match_status_counts"]
        print(json.dumps({"out": str(Path(args.out)), "match_status_counts": counts,
                          "human_review_rows": manifest["human_review_rows"],
                          "fetch_authorized_count": 0, "training_eligible_count": 0}, ensure_ascii=False))
        return 0
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
