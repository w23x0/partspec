"""Source check: a quoted datasheet string must be printed on its cited PDF page.

The PDF is re-read with ``pdftotext -layout`` (poppler) and compared after
collapsing whitespace.  Any JSON object carrying ``{"page": int, "quote": str}``
is a citation, wherever it sits in the document: a pin table's ``source``, a
decision's ``source_ref`` in ``engineering-log.jsonl``, or a hand-written list.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from kicad_partspec.findings import FAIL, NOT_RUN, Finding, overall_status

_WHITESPACE = re.compile(r"\s+")
_MAX_HINT_GAP = 8  # other tokens allowed between the quoted ones when suggesting a fix


def normalize(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip()


def page_texts(pdf: Path, *, timeout: int = 120) -> list[str]:
    """Return the layout text of each page, index 0 being page 1."""
    try:
        result = subprocess.run(
            ["pdftotext", "-layout", str(pdf), "-"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("pdftotext was not found on PATH (install poppler-utils)") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"pdftotext timed out after {timeout} seconds") from exc
    if result.returncode != 0:
        raise RuntimeError(f"pdftotext failed on {pdf}: {result.stderr.strip()}")
    pages = result.stdout.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()  # pdftotext ends the last page with a form feed
    return pages


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def citations(data: Any, path: str = "") -> Iterator[tuple[str, dict[str, Any]]]:
    """Every object holding both ``page`` and ``quote``, with its JSON path, in document order."""
    if isinstance(data, dict):
        if "page" in data and "quote" in data:
            yield path, data
        for key, value in data.items():
            yield from citations(value, f"{path}.{key}" if path else str(key))
    elif isinstance(data, list):
        for index, value in enumerate(data):
            yield from citations(value, f"{path}[{index}]")


def suggest_quote(quote: str, page: str) -> str | None:
    """The shortest stretch of the page that holds the quote's tokens in order, or None.

    Layout text often puts other labels between numbers that belong together
    (``1.0 C 0.8``); quoting that stretch verbatim passes the check.
    """
    wanted = normalize(quote).split(" ")
    tokens = normalize(page).split(" ")
    best: list[str] | None = None
    limit = len(wanted) + _MAX_HINT_GAP
    for start, token in enumerate(tokens):
        if token != wanted[0]:
            continue
        position, matched = start, 1
        while matched < len(wanted) and position + 1 < min(len(tokens), start + limit):
            position += 1
            if tokens[position] == wanted[matched]:
                matched += 1
        if matched == len(wanted) and (best is None or position - start + 1 < len(best)):
            best = tokens[start : position + 1]
    if best is None or best == wanted:
        return None
    return " ".join(best)


def check_quotes(data: Any, pages: list[str], *, pdf_sha256: str | None = None) -> tuple[list[Finding], int, int]:
    """Compare every citation with the text of its page; return (findings, checked, matched).

    A citation that carries its own ``sha256`` different from ``pdf_sha256`` belongs to another
    PDF: it is reported ``not_run``, never matched against this one.
    """
    normalized: dict[int, str] = {}
    findings: list[Finding] = []
    checked = matched = 0
    for path, source in citations(data):
        page, quote = source.get("page"), source.get("quote")
        if isinstance(page, bool) or not isinstance(page, int) or not isinstance(quote, str) or not quote.strip():
            findings.append(
                Finding(
                    "quote.invalid",
                    FAIL,
                    f"{path} needs an integer page and a non-empty quote.",
                    path=path,
                    actual={"page": page, "quote": quote},
                )
            )
            continue
        cited = source.get("sha256")
        if pdf_sha256 is not None and isinstance(cited, str) and cited.lower() != pdf_sha256:
            findings.append(
                Finding(
                    "quote.other_pdf",
                    NOT_RUN,
                    f"{path} cites a PDF with SHA-256 {cited}; check it against that file.",
                    path=path,
                    expected=cited,
                    actual=pdf_sha256,
                )
            )
            continue
        checked += 1
        if not 1 <= page <= len(pages):
            findings.append(
                Finding(
                    "quote.page_out_of_range",
                    FAIL,
                    f"{path}.page {page} is outside the PDF (1..{len(pages)}); cite the PDF page index "
                    "the quote is printed on.",
                    path=f"{path}.page",
                    expected=f"1..{len(pages)}",
                    actual=page,
                )
            )
            continue
        text = normalized.setdefault(page, normalize(pages[page - 1]))
        if normalize(quote) in text:
            matched += 1
            continue
        hint = suggest_quote(quote, text)
        advice = (
            f" The page prints these tokens as {hint!r}; quote exactly that."
            if hint
            else " Copy the text exactly as printed by `pdftotext -layout`, or check the page number."
        )
        findings.append(
            Finding(
                "quote.not_found",
                FAIL,
                f"{path}.quote does not appear on PDF page {page}." + advice,
                path=f"{path}.quote",
                expected=hint,
                actual=quote,
            )
        )
    return findings, checked, matched


def quote_check(data: Any, pdf: Path, *, expected_sha256: str | None = None) -> dict[str, Any]:
    """Run the source check of every citation in ``data`` against ``pdf``."""
    findings: list[Finding] = []
    report: dict[str, Any] = {"schema": "partspec.quote-check/v1", "pdf": str(pdf), "checked": 0, "matched": 0}
    try:
        digest = sha256_of(pdf)
    except OSError as exc:
        findings.append(Finding("quote.pdf_unreadable", FAIL, f"cannot read {pdf}: {exc}"))
        return _finish(report, findings, ran=False)
    report["sha256"] = digest
    if expected_sha256 is not None and expected_sha256.lower() != digest:
        findings.append(
            Finding(
                "quote.sha256_mismatch",
                FAIL,
                f"the PDF's SHA-256 is {digest}, not {expected_sha256}; use the PDF the quotes were taken from.",
                expected=expected_sha256,
                actual=digest,
            )
        )
        return _finish(report, findings, ran=False)
    try:
        pages = page_texts(pdf)
    except RuntimeError as exc:
        findings.append(Finding("quote.unavailable", NOT_RUN, f"{exc}; no quote was checked."))
        return _finish(report, findings, ran=False)
    report["page_count"] = len(pages)
    found, report["checked"], report["matched"] = check_quotes(data, pages, pdf_sha256=digest)
    findings.extend(found)
    if not report["checked"] and not findings:
        findings.append(Finding("quote.none", NOT_RUN, "the document holds no {page, quote} citation to check."))
        return _finish(report, findings, ran=False)
    return _finish(report, findings, ran=True)


def _finish(report: dict[str, Any], findings: list[Finding], *, ran: bool) -> dict[str, Any]:
    report["status"] = overall_status(findings, ran=ran)
    report["passed"] = report["status"] in ("pass", "warn")
    report["findings"] = [item.to_dict() for item in findings]
    return report
