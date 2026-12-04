import pytest

from kanon.identifier_normalization import (
    InvalidIdentifier,
    detect_from_url,
    normalize_arxiv,
    normalize_doi,
    normalize_openalex,
    normalize_provider_id,
)


# ---------------------------------------------------------------- DOI

@pytest.mark.parametrize("raw", [
    "10.1234/Example.1",
    "https://doi.org/10.1234/example.1",
    "http://dx.doi.org/10.1234/EXAMPLE.1",
    "doi:10.1234/example.1",
    "DOI: 10.1234/example.1".replace(" ", ""),
    "https://doi.org/10.1234/example.1?utm_source=x#frag",
])
def test_doi_forms_normalize_to_same_key(raw):
    assert normalize_doi(raw).key == "doi:10.1234/example.1"


def test_doi_url_with_query_records_rule():
    ident = normalize_doi("https://doi.org/10.1234/a?x=1")
    assert ident.extraction_rule == "doi_url_path_query_or_fragment_dropped"
    assert ident.raw_value == "https://doi.org/10.1234/a?x=1"


def test_doi_percent_encoded_url():
    assert normalize_doi("https://doi.org/10.1000/abc%2Fdef").normalized_value == "10.1000/abc/def"


@pytest.mark.parametrize("raw", ["", "   ", "11.1234/x", "10.12/x", "10.1234", "https://example.org/10.1234/x",
                                 "10.1234/a b", None, 42])
def test_invalid_doi(raw):
    with pytest.raises(InvalidIdentifier):
        normalize_doi(raw)


def test_doi_trailing_punctuation_is_kept_and_flagged():
    ident = normalize_doi("10.1234/abc.")
    assert ident.normalized_value == "10.1234/abc."
    assert "trailing_punctuation_kept" in ident.warnings


# ---------------------------------------------------------------- OpenAlex

@pytest.mark.parametrize("raw", [
    "W1234567890", "w1234567890", "https://openalex.org/W1234567890",
    "https://openalex.org/works/W1234567890", "https://api.openalex.org/works/w1234567890",
    "openalex:W1234567890",
])
def test_openalex_forms(raw):
    assert normalize_openalex(raw).key == "openalex:W1234567890"


@pytest.mark.parametrize("raw", ["A123", "https://openalex.org/A5000", "W12x", "https://example.org/W1",
                                 "https://api.openalex.org/authors/A1", ""])
def test_invalid_openalex(raw):
    with pytest.raises(InvalidIdentifier):
        normalize_openalex(raw)


# ---------------------------------------------------------------- arXiv

def test_arxiv_versioned_and_base_keys():
    ident = normalize_arxiv("https://arxiv.org/abs/2301.01234v2")
    assert ident.key == "arxiv:2301.01234v2"
    assert ident.base_key == "arxiv_base:2301.01234"


def test_arxiv_unversioned_key_differs_from_versioned():
    a, b = normalize_arxiv("2301.01234"), normalize_arxiv("arXiv:2301.01234v1")
    assert a.key != b.key
    assert a.base_key == b.base_key


def test_arxiv_pdf_url_and_old_style():
    assert normalize_arxiv("https://arxiv.org/pdf/2301.01234v3.pdf").key == "arxiv:2301.01234v3"
    assert normalize_arxiv("hep-th/9901001v2").base_key == "arxiv_base:hep-th/9901001"
    assert normalize_arxiv("math.GT/0309136").key == "arxiv:math.gt/0309136"


@pytest.mark.parametrize("raw", ["2301.123", "arxiv.org/abs/2301.01234", "https://example.org/abs/2301.01234",
                                 "https://arxiv.org/list/cs.AI/recent", "10.48550/arXiv.2301.01234"])
def test_invalid_arxiv(raw):
    with pytest.raises(InvalidIdentifier):
        normalize_arxiv(raw)


# ---------------------------------------------------------------- namespaces

def test_provider_namespace_isolated():
    a = normalize_provider_id("crossref", "W1234567890")
    b = normalize_openalex("W1234567890")
    assert a.key == "provider:crossref:W1234567890"
    assert a.key != b.key
    assert normalize_provider_id("crossref", "x").key != normalize_provider_id("jstage", "x").key


def test_provider_invalid_name():
    with pytest.raises(InvalidIdentifier):
        normalize_provider_id("bad name", "x")


def test_arxiv_doi_is_not_converted_to_arxiv():
    ident = normalize_doi("10.48550/arXiv.2301.01234")
    assert ident.identifier_type == "doi"
    assert ident.key == "doi:10.48550/arxiv.2301.01234"


def test_detect_from_url():
    assert detect_from_url("https://doi.org/10.1/x") == "doi"
    assert detect_from_url("https://openalex.org/W1") == "openalex"
    assert detect_from_url("https://arxiv.org/abs/2301.01234") == "arxiv"
    assert detect_from_url("https://example.org/10.1234/x") is None
    assert detect_from_url("10.1234/x") is None
