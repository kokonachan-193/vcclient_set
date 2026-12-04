from pathlib import Path

import pytest

from kanon.identifier_evidence import (
    InputError,
    extract_identifiers,
    inventory_fields,
    parse_provider_arg,
    read_jsonl,
    sha256_bytes,
    write_bytes_and_hash,
)


def keys(result):
    return sorted(o.identifier.key for o in result.observations)


def test_extracts_direct_ids_container_and_resolver_urls():
    rec = {
        "candidate_id": "c1",
        "doi": "https://doi.org/10.1234/ABC",
        "ids": {"openalex": "https://openalex.org/W1", "mag": "123"},
        "source_url": "https://arxiv.org/abs/2301.01234v1",
        "work_identity": "openalex:W1",
        "title": "10.9999/not-an-identifier-field",
    }
    assert keys(extract_identifiers(rec)) == [
        "arxiv:2301.01234v1", "doi:10.1234/abc", "openalex:W1"]


def test_relation_fields_are_never_used():
    rec = {
        "id": "https://openalex.org/W1",
        "referenced_works": ["https://openalex.org/W2", "https://openalex.org/W3"],
        "related_works": ["https://openalex.org/W4"],
        "reference": [{"DOI": "10.1/other"}],
    }
    assert keys(extract_identifiers(rec, "openalex")) == ["openalex:W1"]


def test_nested_locations_not_used_but_inventoried(tmp_path):
    rec = {"id": "https://openalex.org/W1",
           "primary_location": {"landing_page_url": "https://doi.org/10.5/x"}}
    assert keys(extract_identifiers(rec, "openalex")) == ["openalex:W1"]
    p = tmp_path / "a.jsonl"
    p.write_bytes(b'{"id": "https://openalex.org/W1", "primary_location": {"landing_page_url": "https://doi.org/10.5/x"}}\n')
    records, _ = read_jsonl(p, "a")
    inv = inventory_fields(records)
    entry = inv["primary_location.landing_page_url"]
    assert entry["identifier_shaped_values"] == {"doi": 1}
    assert entry["location_scanned_for_matching"] is False


def test_declared_field_is_used():
    rec = {"meta": {"doi": "10.1234/x"}}
    assert keys(extract_identifiers(rec)) == []
    assert keys(extract_identifiers(rec, extra_fields={"meta.doi": "doi"})) == ["doi:10.1234/x"]


def test_invalid_values_are_rejected_with_reason():
    result = extract_identifiers({"doi": "not-a-doi", "openalex_id": "A12"})
    assert result.observations == []
    assert {r["source_field"] for r in result.rejected} == {"doi", "openalex_id"}


def test_crossref_identity_field():
    assert keys(extract_identifiers({"DOI": "10.1234/Y", "URL": "https://doi.org/10.1234/y"}, "crossref")) == [
        "doi:10.1234/y"]


def test_read_jsonl_crlf_and_lf_give_same_record_hashes(tmp_path):
    a, b = tmp_path / "lf.jsonl", tmp_path / "crlf.jsonl"
    a.write_bytes(b'{"x": 1}\n{"x": 2}\n')
    b.write_bytes(b'{"x": 1}\r\n{"x": 2}\r\n')
    ra, _ = read_jsonl(a, "a")
    rb, _ = read_jsonl(b, "b")
    assert [r.sha256 for r in ra] == [r.sha256 for r in rb]


def test_read_jsonl_reports_bad_lines(tmp_path):
    p = tmp_path / "bad.jsonl"
    p.write_bytes(b'{"x": 1}\n[1,2]\n{broken\n')
    records, problems = read_jsonl(p, "bad")
    assert len(records) == 1
    assert [pr["reason"].split(":")[0] for pr in problems] == ["not_a_json_object", "invalid_json"]


def test_write_bytes_hash_matches_disk(tmp_path):
    p = tmp_path / "o.jsonl"
    data = "日本語\r\n".encode("utf-8")
    meta = write_bytes_and_hash(p, data)
    assert meta["sha256"] == sha256_bytes(p.read_bytes())


def test_provider_arg_parsing(tmp_path):
    assert parse_provider_arg("crossref=x.jsonl")[0:2] == ("crossref", "declared")
    assert parse_provider_arg(str(Path("data/openalex-ja/openalex-works.jsonl")))[0:2] == ("openalex", "filename")
    with pytest.raises(InputError):
        parse_provider_arg("data/unknown/works.jsonl")
