import csv
import hashlib
import io
import json
from pathlib import Path

import pytest

from conftest import read_jsonl, write_jsonl, write_report
from kanon.identifier_reconciliation import REVIEW_COLUMNS, main


def run(args, out):
    return main(args + ["--out", str(out)])


def statuses(out):
    return sorted(r["match_status"] for r in read_jsonl(out / "identifier-match-matrix.jsonl"))


def pair_rows(out):
    return [r for r in read_jsonl(out / "identifier-match-matrix.jsonl") if r["profile"] and r["candidate"]]


def dir_hashes(d: Path):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(d.iterdir())}


# ---------------------------------------------------------------- diagnosis of the observed 0-match state

def test_zero_match_reproduction_is_explained(dataset, tmp_path):
    """Profiles carry DOIs/one OpenAlex ID, candidates carry other works and types: 0 pairs, explained."""
    profiles = [{"candidate_id": f"p{i}", "doi": f"10.1000/p{i}", "discovery_run_id": "run-A"} for i in range(9)]
    profiles.append({"candidate_id": "p9", "openalex_id": "https://openalex.org/W999", "discovery_run_id": "run-A"})
    candidates = ([{"candidate_id": f"c{i}", "doi": f"10.2000/c{i}", "discovery_run_id": "run-B"} for i in range(3)]
                  + [{"candidate_id": "c-oa", "work_identity": "openalex:W5", "discovery_run_id": "run-B"},
                     {"candidate_id": "c-ax", "arxiv_id": "2301.00001v1", "discovery_run_id": "run-B"}])
    d, args = dataset(profiles, candidates)
    out = tmp_path / "out"
    assert run(args, out) == 0
    assert pair_rows(out) == []
    audit = json.loads((out / "identifier-audit-report.json").read_text(encoding="utf-8"))
    assert audit["pairs"] == 0
    assert audit["identifier_counts"]["profiles"]["doi"]["records_with_original"] == 9
    assert audit["identifier_counts"]["profiles"]["openalex"]["records_with_original"] == 1
    diag = audit["diagnosis"]
    assert diag["namespace_overlap"]["doi"] == {"profile_distinct": 9, "candidate_distinct": 3, "shared": 0}
    assert any("discovery_run_id" in f for f in diag["findings"])
    assert any("no explicit identifier key is shared" in f for f in diag["findings"])


# ---------------------------------------------------------------- matching

def test_exact_match_across_forms(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "doi": "10.1234/ABC"}],
                      [{"candidate_id": "c1", "doi": "https://doi.org/10.1234/abc"}])
    out = tmp_path / "out"
    assert run(args, out) == 0
    rows = pair_rows(out)
    assert [r["match_status"] for r in rows] == ["exact_match"]
    assert rows[0]["automatic_confirmation"] is False
    assert rows[0]["shared_keys"] == ["doi:10.1234/abc"]


def test_multiple_exact_matches(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "doi": "10.1234/abc"}],
                      [{"candidate_id": "c1", "doi": "10.1234/abc"}, {"candidate_id": "c2", "doi": "10.1234/ABC"}])
    out = tmp_path / "out"
    run(args, out)
    assert [r["match_status"] for r in pair_rows(out)] == ["multiple_exact_matches"] * 2


def test_arxiv_family_is_not_exact(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "arxiv_id": "2301.01234v1"}],
                      [{"candidate_id": "c1", "arxiv_id": "2301.01234v2"}])
    out = tmp_path / "out"
    run(args, out)
    assert [r["match_status"] for r in pair_rows(out)] == ["arxiv_version_family_match"]


def test_conflicting_identifiers(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "doi": "10.1001/a", "openalex_id": "W1"}],
                      [{"candidate_id": "c1", "doi": "10.1001/b", "openalex_id": "W1"}])
    out = tmp_path / "out"
    run(args, out)
    rows = pair_rows(out)
    assert rows[0]["match_status"] == "identifier_conflict"
    assert rows[0]["conflicting_identifier_types"] == ["doi"]


def test_same_title_different_ids_do_not_match(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "title": "同じタイトル", "doi": "10.1001/a"}],
                      [{"candidate_id": "c1", "title": "同じタイトル", "doi": "10.1001/b"}])
    out = tmp_path / "out"
    run(args, out)
    assert pair_rows(out) == []


def test_different_titles_same_id_is_only_a_candidate(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "title": "A", "doi": "10.1001/a"}],
                      [{"candidate_id": "c1", "title": "全く別", "doi": "10.1001/a"}])
    out = tmp_path / "out"
    run(args, out)
    rows = pair_rows(out)
    assert rows[0]["match_status"] == "exact_match"
    review = list(csv.DictReader(io.StringIO((out / "identifier-review.csv").read_bytes().decode("utf-8-sig"))))
    assert review[0]["decision"] == ""


def test_cross_namespace_strings_never_match(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "openalex_id": "W1"}],
                      [{"candidate_id": "c1", "provider": "crossref", "work_identity": "W1"}])
    out = tmp_path / "out"
    run(args, out)
    assert pair_rows(out) == []


def test_missing_and_invalid_identifiers(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1"}, {"candidate_id": "p2", "doi": "garbage"}],
                      [{"candidate_id": "c1", "doi": "10.1001/x"}])
    out = tmp_path / "out"
    run(args, out)
    rows = read_jsonl(out / "identifier-match-matrix.jsonl")
    by_id = {(r["profile"] or r["candidate"])["record_id"]: r for r in rows}
    assert by_id["p1"]["match_status"] == "no_identifier_match"
    assert by_id["p1"]["reasons"] == ["no_identifiers_found"]
    assert by_id["p2"]["match_status"] == "invalid_identifier"
    rejected = read_jsonl(out / "rejected-identifiers.jsonl")
    assert rejected[0]["raw_value"] == "garbage"


# ---------------------------------------------------------------- supplementation

OA_RECORD = {"id": "https://openalex.org/W77", "doi": "https://doi.org/10.5555/XYZ",
             "ids": {"openalex": "https://openalex.org/W77", "doi": "https://doi.org/10.5555/xyz"},
             "referenced_works": ["https://openalex.org/W1"], "title": "t"}


def test_supplement_from_openalex_record(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "doi": "10.5555/xyz"}],
                      [{"candidate_id": "c1", "work_identity": "openalex:W77"}],
                      provider={"openalex": [OA_RECORD]})
    out = tmp_path / "out"
    assert run(args, out) == 0
    rows = pair_rows(out)
    assert [r["match_status"] for r in rows] == ["exact_match"]
    ledger = {e["evidence_id"]: e for e in read_jsonl(out / "identifier-evidence-ledger.jsonl")}
    supplied = [ledger[e] for e in rows[0]["evidence_ids"] if ledger[e]["value_origin"] == "provider_metadata"]
    assert len(supplied) == 1
    ev = supplied[0]
    assert ev["source_provider"] == "openalex"
    assert ev["linked_by"] == "explicit_provider_record_identity"
    assert ev["link_key"] == "openalex:W77"
    assert ev["source_record_index"] == 0
    assert len(ev["source_record_sha256"]) == 64
    assert ev["human_confirmation_required"] is True
    # referenced works are other papers and must not be attached
    assert not any(e["key"] == "openalex:W1" for e in ledger.values())


def test_supplement_from_crossref_and_arxiv(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "doi": "10.7007/a"}, {"candidate_id": "p2", "arxiv_id": "2301.00002v1"}],
                      [{"candidate_id": "c1", "doi": "10.7007/A"}, {"candidate_id": "c2", "arxiv_id": "2301.00002v1"}],
                      provider={"crossref": [{"DOI": "10.7007/a"}],
                                "arxiv": [{"id": "http://arxiv.org/abs/2301.00002v1",
                                           "doi": "10.8008/arx"}]})
    out = tmp_path / "out"
    run(args, out)
    assert sorted(r["match_status"] for r in pair_rows(out)) == ["exact_match", "exact_match"]
    ledger = read_jsonl(out / "identifier-evidence-ledger.jsonl")
    arx = [e for e in ledger if e["value_origin"] == "provider_metadata" and e["source_provider"] == "arxiv"]
    assert {e["key"] for e in arx} == {"doi:10.8008/arx"}


def test_no_propagation_without_explicit_link(dataset, tmp_path):
    """A provider record for W77 must not attach its DOI to a candidate that lacks W77."""
    d, args = dataset([{"candidate_id": "p1", "doi": "10.5555/xyz"}],
                      [{"candidate_id": "c1", "title": "t"}],
                      provider={"openalex": [OA_RECORD]})
    out = tmp_path / "out"
    run(args, out)
    assert pair_rows(out) == []
    assert not [e for e in read_jsonl(out / "identifier-evidence-ledger.jsonl")
                if e["value_origin"] == "provider_metadata"]


def test_supplements_do_not_chain(dataset, tmp_path):
    """W77 -> DOI via OpenAlex must not then pull in a Crossref record via that supplemented DOI."""
    d, args = dataset([{"candidate_id": "p1", "openalex_id": "W77"}],
                      [{"candidate_id": "c1", "doi": "10.9009/other-from-crossref"}],
                      provider={"openalex": [OA_RECORD],
                                "crossref": [{"DOI": "10.5555/xyz", "URL": "https://doi.org/10.9009/other-from-crossref"}]})
    out = tmp_path / "out"
    run(args, out)
    assert pair_rows(out) == []


def test_unverified_provider_metadata_gives_insufficient_provenance(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "doi": "10.5555/xyz"}],
                      [{"candidate_id": "c1", "work_identity": "openalex:W77"}],
                      provider={"openalex": [OA_RECORD]}, provider_report=False)
    out = tmp_path / "out"
    assert run(args, out) == 0
    assert [r["match_status"] for r in pair_rows(out)] == ["insufficient_provenance"]
    assert run(args + ["--strict"], tmp_path / "out2") == 2


def test_provider_hash_mismatch_stops(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "doi": "10.5555/xyz"}],
                      [{"candidate_id": "c1", "work_identity": "openalex:W77"}],
                      provider={"openalex": [OA_RECORD]})
    (d / "openalex-works.jsonl").write_bytes(b'{"id": "https://openalex.org/W77", "doi": "10.1001/tampered"}\n')
    out = tmp_path / "out"
    assert run(args, out) == 2
    assert not any(out.iterdir())


# ---------------------------------------------------------------- input validation & safety

def test_candidate_hash_mismatch_stops(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "doi": "10.1001/a"}], [{"candidate_id": "c1", "doi": "10.1001/a"}])
    (d / "fulltext-candidates.jsonl").write_bytes(b'{"candidate_id": "c1", "doi": "10.1001/b"}\n')
    assert run(args, tmp_path / "out") == 2


def test_count_mismatch_stops(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "doi": "10.1001/a"}], [{"candidate_id": "c1", "doi": "10.1001/a"}])
    rep = d / "fulltext-discovery-report.json"
    r = json.loads(rep.read_text())
    r["outputs"][0]["records"] = 5
    rep.write_text(json.dumps(r))
    assert run(args, tmp_path / "out") == 2


def test_strict_rejects_bad_lines_non_strict_quarantines(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "doi": "10.1001/a"}], [{"candidate_id": "c1", "doi": "10.1001/a"}])
    cf = d / "fulltext-candidates.jsonl"
    data = cf.read_bytes() + b"{broken\n"
    cf.write_bytes(data)
    write_report(d / "fulltext-discovery-report.json", cf, hashlib.sha256(data).hexdigest(), 2)
    assert run(args + ["--strict"], tmp_path / "strict") == 2
    assert run(args, tmp_path / "lenient") == 0
    rejected = read_jsonl(tmp_path / "lenient" / "rejected-identifiers.jsonl")
    assert any(r.get("quarantined_line") for r in rejected)


def test_inputs_unchanged_and_existing_output_not_overwritten(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "doi": "10.1001/a"}], [{"candidate_id": "c1", "doi": "10.1001/a"}])
    before = dir_hashes(d)
    out = tmp_path / "out"
    assert run(args, out) == 0
    assert dir_hashes(d) == before
    snapshot = dir_hashes(out)
    assert run(args, out) == 2  # not empty -> refused
    assert dir_hashes(out) == snapshot


def test_manifest_hashes_match_disk_and_safety_flags(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "doi": "10.1001/a"}], [{"candidate_id": "c1", "doi": "10.1001/a"}],
                      newline="\r\n")
    out = tmp_path / "out"
    assert run(args, out) == 0
    m = json.loads((out / "identifier-reconciliation-manifest.json").read_text(encoding="utf-8"))
    for o in m["outputs"]:
        assert hashlib.sha256((out / o["path"]).read_bytes()).hexdigest() == o["sha256"]
    for i in m["inputs"]:
        assert len(i["sha256"]) == 64
    assert m["fetch_authorized_count"] == 0 and m["training_eligible_count"] == 0
    assert m["network_accessed"] is False and m["fetch_authorized"] is False and m["training_eligible"] is False
    assert m["rights_review_status"] == "pending" and m["privacy_review_status"] == "pending"


def test_crlf_and_lf_inputs_give_identical_outputs(dataset, tmp_path):
    rows_p = [{"candidate_id": "p1", "doi": "10.1001/a"}]
    rows_c = [{"candidate_id": "c1", "doi": "10.1001/a"}]
    _, args = dataset(rows_p, rows_c, newline="\n")
    run(args, tmp_path / "lf")
    _, args = dataset(rows_p, rows_c, newline="\r\n")
    run(args, tmp_path / "crlf")
    for name in ("identifier-match-matrix.jsonl", "identifier-review.csv", "identifier-evidence-ledger.jsonl"):
        a = json.dumps(sorted(Path(tmp_path / "lf" / name).read_bytes().decode("utf-8-sig").splitlines()))
        b = json.dumps(sorted(Path(tmp_path / "crlf" / name).read_bytes().decode("utf-8-sig").splitlines()))
        assert a == b


def test_profiles_located_via_report(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "doi": "10.1001/a"}], [{"candidate_id": "c1", "doi": "10.1001/a"}])
    out = tmp_path / "out"
    assert run(args, out) == 0
    audit = json.loads((out / "identifier-audit-report.json").read_text(encoding="utf-8"))
    assert audit["inputs"]["profiles"]["verification"]["status"] == "verified"
    assert audit["inputs"]["candidates"]["verification"]["status"] == "verified"


# ---------------------------------------------------------------- review apply

@pytest.fixture
def reviewed(dataset, tmp_path):
    d, args = dataset([{"candidate_id": "p1", "doi": "10.1001/a"}, {"candidate_id": "p2", "doi": "10.1001/b"}],
                      [{"candidate_id": "c1", "doi": "10.1001/a"}, {"candidate_id": "c2", "doi": "10.1001/b"}])
    out = tmp_path / "out"
    assert run(args, out) == 0
    return out


def _read_review(out):
    text = (out / "identifier-review.csv").read_bytes().decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def _write_review(path, rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=REVIEW_COLUMNS, lineterminator="\r\n")
    w.writeheader()
    w.writerows(rows)
    path.write_bytes(b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8"))


def _apply(out, csv_path, dest):
    return main(["apply", "--manifest", str(out / "identifier-reconciliation-manifest.json"),
                 "--reviews", str(csv_path), "--out", str(dest)])


def test_unedited_template_is_skipped(reviewed, tmp_path):
    dest = tmp_path / "rev"
    assert _apply(reviewed, reviewed / "identifier-review.csv", dest) == 0
    rep = json.loads((dest / "identifier-review-apply-report.json").read_text(encoding="utf-8"))
    assert rep["skipped_unedited_rows"] == 2
    assert read_jsonl(dest / "identifier-review-decisions.jsonl") == []


def test_valid_review_applies_to_separate_file(reviewed, tmp_path):
    rows = _read_review(reviewed)
    ledger_ref = rows[0]["evidence_source_record"].split(" | ")[0]
    rows[0].update(decision="confirm_same_work", reviewer="tanaka", reviewed_on="2026-12-04", evidence_url=ledger_ref)
    rows[1].update(decision="request_more_evidence", reviewer="tanaka", reviewed_on="2026-12-04")
    csv_path = tmp_path / "edited.csv"
    _write_review(csv_path, rows)
    before = dir_hashes(reviewed)
    dest = tmp_path / "rev"
    assert _apply(reviewed, csv_path, dest) == 0
    assert dir_hashes(reviewed) == before
    decisions = read_jsonl(dest / "identifier-review-decisions.jsonl")
    by = {d["decision"]: d for d in decisions}
    assert by["confirm_same_work"]["resolved"] is True
    assert by["request_more_evidence"]["resolved"] is False
    assert all(d["fetch_authorized"] is False and d["training_eligible"] is False for d in decisions)


@pytest.mark.parametrize("update", [
    {"reviewer": "x"},                                                        # no decision
    {"decision": "confirm_same_work", "reviewer": "x", "reviewed_on": "2026-12-04"},  # no evidence
    {"decision": "reject_match", "reviewed_on": "2026-12-04"},               # no reviewer
    {"decision": "reject_match", "reviewer": "x", "reviewed_on": "12/04/2026"},   # bad date
    {"decision": "approve", "reviewer": "x", "reviewed_on": "2026-12-04"},   # unknown decision
    {"decision": "confirm_same_work", "reviewer": "x", "reviewed_on": "2026-12-04", "evidence_url": "ledger:ev-nope"},
    {"normalized_identifier": "doi:10.1001/zzz", "decision": "hold", "reviewer": "x", "reviewed_on": "2026-12-04"},
])
def test_invalid_reviews_rejected(reviewed, tmp_path, update):
    rows = _read_review(reviewed)
    rows[0].update(update)
    csv_path = tmp_path / "edited.csv"
    _write_review(csv_path, rows)
    dest = tmp_path / "rev"
    assert _apply(reviewed, csv_path, dest) == 2
    assert not dest.exists()


def test_review_csv_from_other_manifest_rejected(reviewed, tmp_path):
    rows = _read_review(reviewed)
    rows[0]["review_id"] = "rv-0000000000000000"
    csv_path = tmp_path / "edited.csv"
    _write_review(csv_path, rows)
    assert _apply(reviewed, csv_path, tmp_path / "rev") == 2
    csv_path2 = tmp_path / "short.csv"
    _write_review(csv_path2, rows[1:])
    assert _apply(reviewed, csv_path2, tmp_path / "rev2") == 2


def test_tampered_matrix_rejected(reviewed, tmp_path):
    m = reviewed / "identifier-match-matrix.jsonl"
    m.write_bytes(m.read_bytes() + b"\n")
    assert _apply(reviewed, reviewed / "identifier-review.csv", tmp_path / "rev") == 2


def test_module_has_no_network_imports():
    src = "".join(p.read_text(encoding="utf-8") for p in Path(__file__).parents[1].joinpath("kanon").glob("*.py"))
    for banned in ("import requests", "urllib.request", "http.client", "import socket", "httpx", "aiohttp"):
        assert banned not in src
