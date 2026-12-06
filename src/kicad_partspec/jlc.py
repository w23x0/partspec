"""Static checks of a JLCPCB SMT order before it is placed (``jlc-check``).

Inputs are the BOM CSV and CPL (pick-and-place) CSV exported for JLCPCB, for
example by the KiCad ``kicad-jlcpcb-tools`` plugin, and optionally the KiCad
XML netlist of the same design.  Nothing here talks to JLCPCB or LCSC, assigns
part numbers or decides orientation: it reports what the files say.
"""

from __future__ import annotations

import csv
import io
import re
from collections import defaultdict
from typing import Any

from kicad_partspec.findings import FAIL, WARN, Finding, counts, overall_status
from kicad_partspec.netlist import Netlist, passive_value
from kicad_partspec.pins import LCSC_PATTERN

MAX_CSV_BYTES = 8 * 1024 * 1024

_BOM_COLUMNS = {
    "designator": ("designator", "designators", "ref", "refs", "reference", "references"),
    "comment": ("comment", "value", "val"),
    "footprint": ("footprint", "package"),
    "lcsc": ("lcsc part #", "lcsc part", "lcsc part number", "lcsc #", "lcsc", "jlcpcb part #", "jlcpcb part"),
    "library": ("lcsc part type", "library type", "part type", "type", "basic/extended"),
}
_CPL_COLUMNS = {
    "designator": _BOM_COLUMNS["designator"],
    "x": ("mid x", "posx", "pos x", "center-x(mm)", "x"),
    "y": ("mid y", "posy", "pos y", "center-y(mm)", "y"),
    "rotation": ("rotation", "rot"),
    "layer": ("layer", "side"),
    "footprint": ("package", "footprint"),
}
_LAYERS = {
    "top": "top",
    "t": "top",
    "front": "top",
    "f.cu": "top",
    "bottom": "bottom",
    "b": "bottom",
    "back": "bottom",
    "bot": "bottom",
    "b.cu": "bottom",
}
_IMPERIAL = ("01005", "0201", "0402", "0603", "0805", "1206", "1210", "1806", "1812", "2010", "2220", "2512")
_METRIC_TO_IMPERIAL = {
    "0402": "01005",
    "0603": "0201",
    "1005": "0402",
    "1608": "0603",
    "2012": "0805",
    "3216": "1206",
    "3225": "1210",
    "4516": "1806",
    "4532": "1812",
    "5025": "2010",
    "5750": "2220",
    "6332": "2512",
}
_SIZED_PREFIXES = ("R", "C", "L", "FB")
_POLARITY = (
    (("LED",), "led"),
    (("D", "ZD", "TVS"), "diode"),
    (("Q",), "transistor"),
    (("U", "IC"), "ic"),
    (("J", "P", "CN", "CON", "USB"), "connector"),
    (("BT",), "battery"),
    (("Y", "X"), "crystal"),
)
_POLARIZED_CAPACITOR = re.compile(r"CP_|Elec|Tantal|CAPAE|Polar|CASE-[A-E]\b", re.IGNORECASE)


def ref_prefix(ref: str) -> str:
    match = re.match(r"[A-Za-z_]+", ref)
    return match.group(0).upper() if match else ""


def split_designators(text: str) -> list[str]:
    return [item for item in re.split(r"[\s,;]+", text.strip()) if item]


def size_code(footprint: str) -> str | None:
    """Imperial size code (``0603``) printed in a passive footprint name, or None when it is not stated."""
    name = footprint.rsplit(":", 1)[-1]
    paired = re.search(r"(?<!\d)(\d{4,5})_(\d{4})Metric", name)
    if paired and paired.group(1) in _IMPERIAL:
        return paired.group(1)
    metric = re.search(r"(?<!\d)(\d{4})Metric", name, re.IGNORECASE)
    if metric:
        return _METRIC_TO_IMPERIAL.get(metric.group(1))
    bare = re.findall(r"(?<!\d)(\d{4,5})(?!\d)", name)
    imperial = [code for code in bare if code in _IMPERIAL]
    return imperial[0] if len(set(imperial)) == 1 else None


def polarity_category(ref: str, footprint: str, comment: str) -> str | None:
    prefix = ref_prefix(ref)
    if prefix == "C":
        return "polarized_capacitor" if _POLARIZED_CAPACITOR.search(f"{footprint} {comment}") else None
    if prefix in ("D", "LED") and re.search(r"\bLED", footprint.rsplit(":", 1)[-1], re.IGNORECASE):
        return "led"
    for prefixes, category in _POLARITY:
        if prefix in prefixes:
            return category
    return None


def _normalize_header(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().strip("﻿").lower())


def read_csv(text: str, columns: dict[str, tuple[str, ...]], label: str) -> tuple[list[dict[str, str]], list[Finding]]:
    """Rows keyed by canonical column name, plus findings for missing columns."""
    findings: list[Finding] = []
    try:
        dialect: Any = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    try:
        header = next(reader)
    except StopIteration:
        return [], [Finding(f"jlc.{label}_empty", FAIL, f"the {label.upper()} CSV is empty; export it again.")]
    normalized = [_normalize_header(item) for item in header]
    positions: dict[str, int] = {}
    for key, aliases in columns.items():
        for alias in aliases:
            if alias in normalized:
                positions[key] = normalized.index(alias)
                break
    rows: list[dict[str, str]] = []
    for line, values in enumerate(reader, start=2):
        if not any(value.strip() for value in values):
            continue
        row = {key: values[index].strip() if index < len(values) else "" for key, index in positions.items()}
        row["_line"] = str(line)
        rows.append(row)
    return rows, findings


def jlc_check(bom_text: str, cpl_text: str, netlist: Netlist | None = None) -> dict[str, Any]:
    findings: list[Finding] = []

    def add(code: str, status: str, message: str, path: str = "", **values: Any) -> None:
        findings.append(Finding(f"jlc.{code}", status, message, path=path, **values))

    bom_rows, problems = read_csv(bom_text, _BOM_COLUMNS, "bom")
    findings.extend(problems)
    cpl_rows, problems = read_csv(cpl_text, _CPL_COLUMNS, "cpl")
    findings.extend(problems)
    for label, rows, required in (
        ("bom", bom_rows, ("designator", "comment", "footprint", "lcsc")),
        ("cpl", cpl_rows, ("designator", "x", "y", "rotation", "layer")),
    ):
        missing = [key for key in required if rows and key not in rows[0]]
        if missing:
            add(
                f"{label}_columns",
                FAIL,
                f"the {label.upper()} CSV has no {', '.join(missing)} column; export the "
                "JLCPCB format (BOM: Comment, Designator, Footprint, LCSC Part #; CPL: Designator, Mid X, Mid Y, "
                "Rotation, Layer).",
                path=label.upper(),
                expected=list(required),
            )
    if any(item.status == FAIL for item in findings):
        return _report(findings, {}, [], netlist is not None)

    # BOM: one line per part number, designators comma separated.
    bom: dict[str, dict[str, str]] = {}
    lcsc_rows: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in bom_rows:
        where = f"BOM line {row['_line']}"
        refs = split_designators(row["designator"])
        if not refs:
            add("bom_designator", FAIL, f"{where} has no designator; every BOM line names the parts it places.", where)
            continue
        lcsc = row["lcsc"].strip()
        if not lcsc:
            add(
                "lcsc_missing",
                FAIL,
                f"{', '.join(refs)} ({row['comment']}) have no LCSC part number; assign one "
                "or mark the parts DNP so JLCPCB does not assemble them.",
                where,
                refs=refs,
            )
        elif not LCSC_PATTERN.fullmatch(lcsc):
            add(
                "lcsc_invalid",
                FAIL,
                f"{lcsc!r} is not an LCSC part number (C followed by digits, such as C14663).",
                where,
                actual=lcsc,
                refs=refs,
            )
        else:
            lcsc_rows[lcsc].append(row)
        for ref in refs:
            if ref in bom:
                add(
                    "bom_duplicate",
                    FAIL,
                    f"{ref} appears on BOM lines {bom[ref]['_line']} and {row['_line']}; "
                    "keep one line per placed part.",
                    ref,
                )
                continue
            bom[ref] = row

    cpl: dict[str, dict[str, Any]] = {}
    for row in cpl_rows:
        where = f"CPL line {row['_line']}"
        ref = row["designator"]
        if not ref:
            add("cpl_designator", FAIL, f"{where} has no designator.", where)
            continue
        if ref in cpl:
            add(
                "cpl_duplicate",
                FAIL,
                f"{ref} is placed twice in the CPL (lines {cpl[ref]['line']} and {row['_line']}); keep one placement.",
                ref,
            )
            continue
        layer = _LAYERS.get(row["layer"].strip().lower())
        if layer is None:
            add("cpl_layer", FAIL, f"{ref} has layer {row['layer']!r}; use Top or Bottom.", ref, actual=row["layer"])
        rotation: float | None
        try:
            rotation = float(row["rotation"])
        except ValueError:
            rotation = None
            add(
                "cpl_rotation",
                FAIL,
                f"{ref} has rotation {row['rotation']!r}; give degrees as a number.",
                ref,
                actual=row["rotation"],
            )
        for axis in ("x", "y"):
            try:
                float(re.sub(r"\s*mm$", "", row[axis], flags=re.IGNORECASE))
            except ValueError:
                add(
                    "cpl_position",
                    FAIL,
                    f"{ref} has {axis.upper()} {row[axis]!r}; give millimetres as a number.",
                    ref,
                    actual=row[axis],
                )
        cpl[ref] = {"line": row["_line"], "layer": layer, "rotation": rotation, "footprint": row.get("footprint", "")}

    # Three-way consistency.
    dnp: set[str] = set()
    if netlist is not None:
        components = {item.ref: item for item in netlist.components}
        dnp = {item.ref for item in netlist.components if item.dnp}
        for ref in sorted(dnp & cpl.keys()):
            add(
                "dnp_in_cpl",
                FAIL,
                f"{ref} is DNP in the netlist but placed in the CPL; JLCPCB would fit it. "
                "Remove it from the CPL or clear DNP.",
                ref,
            )
        for ref in sorted(dnp & bom.keys()):
            add("dnp_in_bom", WARN, f"{ref} is DNP in the netlist but listed in the BOM; remove it from the BOM.", ref)
        for ref in sorted((bom.keys() | cpl.keys()) - components.keys()):
            add(
                "not_in_netlist",
                FAIL,
                f"{ref} is in the BOM/CPL but not in the netlist; the manufacturing files are "
                "stale. Export them again from the current design.",
                ref,
            )
        for ref in sorted(components):
            item = components[ref]
            if item.dnp or item.exclude_from_bom or item.exclude_from_board or ref in bom:
                continue
            add(
                "not_assembled",
                WARN,
                f"{ref} ({item.value}) is fitted in the netlist but not in the BOM, so JLCPCB "
                "will not assemble it; solder it by hand or add it with an LCSC part number.",
                ref,
            )
        for ref, row in bom.items():
            fitted = components.get(ref)
            if fitted is None or fitted.dnp:
                continue
            netlist_size, bom_size = size_code(fitted.footprint), size_code(row["footprint"])
            if ref_prefix(ref) in _SIZED_PREFIXES and netlist_size and bom_size and netlist_size != bom_size:
                add(
                    "size_mismatch",
                    FAIL,
                    f"{ref} is {netlist_size} in the netlist footprint {fitted.footprint!r} but "
                    f"{bom_size} in the BOM footprint {row['footprint']!r}; the LCSC part will not fit the pads.",
                    ref,
                    expected=netlist_size,
                    actual=bom_size,
                )
            if not _same_value(ref, fitted.value, row["comment"]):
                add(
                    "value_mismatch",
                    WARN,
                    f"{ref} is {fitted.value!r} in the netlist but {row['comment']!r} in the "
                    "BOM; check that the BOM is current.",
                    ref,
                    expected=fitted.value,
                    actual=row["comment"],
                )
            field_lcsc = next(
                (
                    value
                    for key, value in fitted.fields.items()
                    if key.lower() in ("lcsc", "lcsc part #", "jlcpcb part #")
                ),
                "",
            )
            if field_lcsc and row["lcsc"] and field_lcsc != row["lcsc"]:
                add(
                    "lcsc_field_mismatch",
                    FAIL,
                    f"{ref} has LCSC field {field_lcsc} in the schematic but "
                    f"{row['lcsc']} in the BOM; export the BOM again.",
                    ref,
                    expected=field_lcsc,
                    actual=row["lcsc"],
                )
    for ref in sorted(bom.keys() - cpl.keys() - dnp):
        add(
            "missing_in_cpl",
            FAIL,
            f"{ref} is in the BOM but has no CPL placement, so it will not be fitted; "
            "export the CPL again or remove it from the BOM.",
            ref,
        )
    for ref in sorted(cpl.keys() - bom.keys() - dnp):
        add(
            "missing_in_bom",
            FAIL,
            f"{ref} has a CPL placement but no BOM line, so JLCPCB has no part for it; "
            "add it to the BOM or remove the placement.",
            ref,
        )
    for ref in sorted(bom.keys() & cpl.keys()):
        bom_size, cpl_size = size_code(bom[ref]["footprint"]), size_code(cpl[ref]["footprint"] or "")
        if ref_prefix(ref) in _SIZED_PREFIXES and bom_size and cpl_size and bom_size != cpl_size:
            add(
                "size_mismatch",
                FAIL,
                f"{ref} is {bom_size} in the BOM but {cpl_size} in the CPL package column.",
                ref,
                expected=bom_size,
                actual=cpl_size,
            )

    # Part-number hygiene.
    for lcsc, rows in sorted(lcsc_rows.items()):
        sizes = {size_code(row["footprint"]) for row in rows} - {None}
        if len(sizes) > 1:
            listed = sorted(code for code in sizes if code)
            add(
                "lcsc_size_conflict",
                FAIL,
                f"{lcsc} is used with footprints of different sizes ({', '.join(listed)}); "
                "one LCSC part has one package.",
                lcsc,
                actual=listed,
            )
        if len(rows) > 1:
            add("lcsc_split", WARN, f"{lcsc} appears on {len(rows)} BOM lines; merge them into one line.", lcsc)
    groups: dict[tuple[str, float, str], set[str]] = defaultdict(set)
    for ref, row in bom.items():
        kind = {"R": "resistor", "C": "capacitor"}.get(ref_prefix(ref))
        size = size_code(row["footprint"])
        if kind is None or size is None or not LCSC_PATTERN.fullmatch(row["lcsc"]):
            continue
        try:
            value = passive_value(row["comment"].split()[0] if row["comment"] else "", kind)
        except (ValueError, IndexError):
            continue
        groups[(kind, value, size)].add(row["lcsc"])
    for (kind, value, size), numbers in sorted(groups.items()):
        if len(numbers) > 1:
            add(
                "unmerged_passives",
                WARN,
                f"{kind}s of the same value ({value:g}) and size {size} use "
                f"{len(numbers)} LCSC parts ({', '.join(sorted(numbers))}); one part number saves a feeder unless a "
                "tolerance, voltage or dielectric difference is intended.",
                ", ".join(sorted(numbers)),
            )

    placed = sorted(bom.keys() & cpl.keys())
    unique = sorted({bom[ref]["lcsc"] for ref in placed if LCSC_PATTERN.fullmatch(bom[ref]["lcsc"])})
    libraries: str | dict[str, int] = "unknown"
    if bom_rows and "library" in bom_rows[0]:
        tally: dict[str, set[str]] = defaultdict(set)
        for ref in placed:
            tally[(bom[ref].get("library") or "unknown").strip().lower() or "unknown"].add(bom[ref]["lcsc"])
        libraries = {key: len(value) for key, value in sorted(tally.items())}
    summary = {
        "placements": len(placed),
        "unique_lcsc_count": len(unique),
        "unique_lcsc": unique,
        "library_types": libraries,
        "dnp": sorted(dnp),
    }
    review = []
    for ref in placed:
        category = polarity_category(ref, bom[ref]["footprint"], bom[ref]["comment"])
        if category is None:
            continue
        review.append(
            {
                "ref": ref,
                "category": category,
                "rotation": cpl[ref]["rotation"],
                "layer": cpl[ref]["layer"],
                "footprint": bom[ref]["footprint"],
                "lcsc": bom[ref]["lcsc"],
                "check": "compare pin 1 / polarity marking with the JLCPCB DFM preview before ordering",
            }
        )
    return _report(findings, summary, review, netlist is not None)


def _same_value(ref: str, left: str, right: str) -> bool:
    if left.strip().lower() == right.strip().lower():
        return True
    kind = {"R": "resistor", "C": "capacitor"}.get(ref_prefix(ref))
    if kind is None:
        return False
    try:
        a, b = passive_value(left.split()[0], kind), passive_value(right.split()[0], kind)
    except (ValueError, IndexError):
        return False
    return abs(a - b) <= 1e-9 * max(abs(a), abs(b), 1e-15)


def _report(
    findings: list[Finding], summary: dict[str, Any], review: list[dict[str, Any]], netlist_checked: bool
) -> dict[str, Any]:
    status = overall_status(findings)
    return {
        "schema": "partspec.jlc-check/v1",
        "status": status,
        "passed": status in ("pass", "warn"),
        "counts": counts(findings),
        "findings": [item.to_dict() for item in findings],
        "summary": summary,
        "polarity_review_items": review,
        "coverage": {
            "bom_cpl": "checked",
            "netlist": "checked" if netlist_checked else "not_run",
            "lcsc_stock_and_price": "not_run",
            "dfm_preview": "not_run",
        },
    }
