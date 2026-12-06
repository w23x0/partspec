"""Datasheet quote verification against real pdftotext output of a generated PDF."""

import json

import pytest

from conftest import EXAMPLES, HAS_PDFTOTEXT
from kicad_partspec.verify import quotes
from kicad_partspec.verify.quotes import check_quotes, citations, quote_check, suggest_quote

PINS = json.loads((EXAMPLES / "pins" / "xmpl-4.json").read_text())


def _ids(report):
    return {finding["id"] for finding in report["findings"]}


def test_citations_are_found_anywhere_and_matching_ignores_whitespace():
    found = [path for path, _ in citations({"a": [{"page": 1, "quote": "x"}], "b": {"c": {"page": 2, "quote": "y"}}})]
    assert found == ["a[0]", "b.c"]
    pages = ["1   VIN   Supply\n input", "other"]
    findings, checked, matched = check_quotes({"p": {"page": 1, "quote": "1 VIN Supply input"}}, pages)
    assert (findings, checked, matched) == ([], 1, 1)
    findings, checked, _ = check_quotes({"p": {"page": 3, "quote": "x"}, "q": {"page": "1", "quote": "x"}}, pages)
    assert [item.id for item in findings] == ["quote.page_out_of_range", "quote.invalid"] and checked == 1
    other, checked, _ = check_quotes({"p": {"page": 1, "quote": "x", "sha256": "a" * 64}}, pages, pdf_sha256="b" * 64)
    assert other[0].id == "quote.other_pdf" and other[0].status == "not_run" and checked == 0
    assert suggest_quote("Dropout 0.8 V", "Dropout 1.0 C 0.8 V") == "Dropout 1.0 C 0.8 V"


@pytest.mark.skipif(not HAS_PDFTOTEXT, reason="pdftotext not installed")
def test_example_pin_table_quotes_match_the_pdf(datasheet):
    report = quote_check(PINS, datasheet)
    assert report["status"] == "pass" and report["passed"]
    assert report["checked"] == report["matched"] == 4 and report["page_count"] == 2


@pytest.mark.skipif(not HAS_PDFTOTEXT, reason="pdftotext not installed")
def test_wrong_quotes_pages_and_pdfs_fail(datasheet):
    data = {"a": {"page": 2, "quote": "Dropout 0.8 V"}, "b": {"page": 1, "quote": "Dropout 1.0 C 0.8 V"}}
    report = quote_check(data, datasheet)
    assert not report["passed"] and report["matched"] == 0
    assert report["findings"][0]["expected"] == "Dropout 1.0 C 0.8 V"
    mismatch = quote_check(PINS, datasheet, expected_sha256="0" * 64)
    assert _ids(mismatch) == {"quote.sha256_mismatch"} and mismatch["status"] == "fail"
    assert quote_check({}, datasheet)["status"] == "not_run"


def test_missing_pdftotext_is_not_run_never_pass(datasheet, monkeypatch):
    def unavailable(pdf, *, timeout=120):
        raise RuntimeError("pdftotext was not found on PATH (install poppler-utils)")

    monkeypatch.setattr(quotes, "page_texts", unavailable)
    report = quote_check(PINS, datasheet)
    assert report["status"] == "not_run" and not report["passed"]
    assert _ids(report) == {"quote.unavailable"}


def test_unreadable_pdf_fails(tmp_path):
    report = quote_check(PINS, tmp_path / "missing.pdf")
    assert report["status"] == "fail" and _ids(report) == {"quote.pdf_unreadable"}
