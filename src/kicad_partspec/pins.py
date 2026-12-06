"""Minimal pin tables that bind a netlist component to its physical pins.

A pin table is deliberately small::

    {"mpn": "XC6206P332MR", "lcsc": "C5446",
     "pins": [{"number": "1", "name": "VSS", "electrical_type": "power_in",
               "source": {"page": 2, "quote": "1 VSS Ground"}}]}

``lcsc`` and each pin's ``source`` are optional.  A ``source`` is a datasheet
page and verbatim quote that ``quote-check`` can verify against the PDF.  Any
other keys are ignored, so an older, larger part description still binds.
"""

from __future__ import annotations

import re
from typing import Any

from kicad_partspec.findings import FAIL, Finding

# KiCad symbol pin electrical types (the names used in .kicad_sym files).
ELECTRICAL_TYPES = (
    "input",
    "output",
    "bidirectional",
    "tri_state",
    "passive",
    "free",
    "unspecified",
    "power_in",
    "power_out",
    "open_collector",
    "open_emitter",
    "no_connect",
)
LCSC_PATTERN = re.compile(r"C[1-9]\d*")


def check_pin_table(data: Any, path: str = "") -> list[Finding]:
    """Every structural problem of a pin table, with a JSON path prefixed by ``path``."""
    findings: list[Finding] = []
    prefix = f"{path}." if path else ""

    def error(where: str, message: str, actual: Any = None) -> None:
        findings.append(Finding("pins.invalid", FAIL, message, path=f"{prefix}{where}".rstrip("."), actual=actual))

    if not isinstance(data, dict):
        error("", "a pin table must be a JSON object with mpn and pins", type(data).__name__)
        return findings
    mpn = data.get("mpn")
    if not isinstance(mpn, str) or not mpn.strip():
        error("mpn", "mpn must be a non-empty string", mpn)
    lcsc = data.get("lcsc")
    if lcsc is not None and (not isinstance(lcsc, str) or not LCSC_PATTERN.fullmatch(lcsc)):
        error("lcsc", "lcsc must be an LCSC part number such as C5446, or be left out", lcsc)
    pins = data.get("pins")
    if not isinstance(pins, list) or not pins:
        error("pins", "pins must be a non-empty list of {number, name, electrical_type}", pins)
        return findings
    seen: set[str] = set()
    for index, pin in enumerate(pins):
        where = f"pins[{index}]"
        if not isinstance(pin, dict):
            error(where, "each pin must be an object", pin)
            continue
        number = pin.get("number")
        if not isinstance(number, str) or not number.strip():
            error(f"{where}.number", 'pin number must be a quoted string such as "7" (physical pad number)', number)
        elif number in seen:
            error(f"{where}.number", f"pin number {number!r} appears twice; each physical pad is listed once", number)
        else:
            seen.add(number)
        name = pin.get("name")
        if not isinstance(name, str) or not name.strip():
            error(f"{where}.name", "pin name must be a non-empty string", name)
        kind = pin.get("electrical_type")
        if kind not in ELECTRICAL_TYPES:
            error(f"{where}.electrical_type", f"electrical_type must be one of {', '.join(ELECTRICAL_TYPES)}", kind)
        source = pin.get("source")
        if source is not None and (
            not isinstance(source, dict)
            or isinstance(source.get("page"), bool)
            or not isinstance(source.get("page"), int)
            or source["page"] < 1
            or not isinstance(source.get("quote"), str)
            or not source["quote"].strip()
        ):
            error(f"{where}.source", "source must be {page: PDF page index >= 1, quote: verbatim text}", source)
    return findings


def pin_types(data: dict[str, Any]) -> dict[str, str]:
    """Physical pin number to electrical type, for a table that passed ``check_pin_table``."""
    return {pin["number"]: pin["electrical_type"] for pin in data["pins"]}
