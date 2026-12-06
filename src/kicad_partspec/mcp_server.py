"""MCP server exposing the same checks as the CLI.

Paths are confined to ``PARTSPEC_WORKSPACE`` (default: the working directory).
Every report carries ``status`` in ``pass | fail | warn | not_run``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from kicad_partspec import __version__, api, engineering_log
from kicad_partspec.artifacts import read_json

mcp = MCPServer(
    "PartSpec",
    version=__version__,
    instructions=(
        "Deterministic checks for a KiCad design built and assembled at JLCPCB. "
        "partspec_jlc_check checks the JLCPCB BOM and CPL before ordering; partspec_testability_check checks "
        "test points and writes a bring-up measurement sheet; partspec_circuit_import / partspec_circuit_check "
        "check physical-pin connectivity and explicit requirements; partspec_quote_check proves a datasheet quote "
        "is printed on its page; partspec_prepare / partspec_read_pages help read a datasheet; partspec_erc_drc "
        "runs KiCad ERC/DRC when kicad-cli is installed; partspec_log_append / partspec_log_verify keep "
        "engineering-log.jsonl. A not_run check did not execute and is not a pass. The log holds objective facts "
        "only. Paths must be inside PARTSPEC_WORKSPACE."
    ),
)

_READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
_NEW_FILES = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)


def workspace() -> Path:
    return Path(os.environ.get("PARTSPEC_WORKSPACE") or Path.cwd()).resolve()


def _path(value: str, *, what: str, must_exist: bool = False) -> Path:
    root = workspace()
    candidate = Path(value).expanduser()
    resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if not resolved.is_relative_to(root):
        raise ToolError(f"{what} {value!r} is outside the workspace {root}; use a path inside it.")
    if must_exist and not resolved.exists():
        raise ToolError(f"{what} {value!r} does not exist (looked for {resolved}).")
    return resolved


def _optional(value: str | None, *, what: str, must_exist: bool = True) -> Path | None:
    return _path(value, what=what, must_exist=must_exist) if value else None


def _json_file(value: str, *, what: str) -> Any:
    path = _path(value, what=what, must_exist=True)
    try:
        return read_json(path)
    except (OSError, UnicodeError) as exc:
        raise ToolError(f"cannot read {path}: {exc}") from exc
    except ValueError as exc:
        raise ToolError(f"{path} is not valid JSON: {exc}") from exc


def _one(path: str | None, inline: Any, *, what: str) -> Any:
    if (path is None) == (inline is None):
        raise ToolError(f"pass exactly one of {what}_path or {what}.")
    return _json_file(path, what=f"{what}_path") if path is not None else inline


@mcp.tool(annotations=_READ_ONLY)
def partspec_jlc_check(bom_path: str, cpl_path: str, netlist_path: str | None = None) -> dict[str, Any]:
    """Check a JLCPCB SMT order before placing it: LCSC part numbers on every placed part, BOM/CPL/netlist
    designators one-to-one (DNP parts not placed), passive size codes consistent, unmerged passives, and a
    polarity_review_items list (diodes, LEDs, polarized capacitors, ICs, connectors) with CPL rotation and layer
    to compare with the JLCPCB DFM preview. Reads CSV files only; does not contact JLCPCB or LCSC.
    """
    return api.jlc_check(
        _path(bom_path, what="bom_path", must_exist=True),
        _path(cpl_path, what="cpl_path", must_exist=True),
        netlist=_optional(netlist_path, what="netlist_path"),
    )


@mcp.tool(annotations=_NEW_FILES)
def partspec_testability_check(
    config_path: str | None = None,
    config: dict[str, Any] | None = None,
    netlist_path: str | None = None,
    circuit_path: str | None = None,
    sheet_out: str | None = None,
    markdown_out: str | None = None,
) -> dict[str, Any]:
    """Check that ground, each declared rail and key signal has a test point (TP pad, TestPoint footprint or a
    registered access point), that isolate rails have a jumper or 0 ohm break point, and build a bring-up sheet:
    step 1 unpowered resistance to ground, step 2 rail voltages from the input rail downstream.

    config uses schema partspec.testability/v1: {ground, rails: [{net, min_v, max_v, from?, isolate?,
    nominal_v?, min_resistance_ohm?}], signals?, access_points?, test_point_prefixes?}. Pass exactly one of
    netlist_path (KiCad XML) or circuit_path (partspec.circuit/v1). sheet_out / markdown_out must be new files.
    """
    document = _one(config_path, config, what="config")
    return api.testability_check(
        document,
        netlist=_optional(netlist_path, what="netlist_path"),
        circuit=_optional(circuit_path, what="circuit_path"),
        sheet_out=_optional(sheet_out, what="sheet_out", must_exist=False),
        markdown_out=_optional(markdown_out, what="markdown_out", must_exist=False),
    )


@mcp.tool(annotations=_NEW_FILES)
def partspec_circuit_import(
    manifest_path: str | None = None,
    manifest: dict[str, Any] | None = None,
    out_dir: str | None = None,
) -> dict[str, Any]:
    """Import a KiCad XML netlist with explicit per-reference bindings (schema partspec.circuit-import/v1):
    each reference binds a pin table via pins_path ({mpn, lcsc?, pins: [{number, name, electrical_type,
    source?}]}) or a passive kind resistor/capacitor. Passive values come from labels such as 4k7 or 22uF;
    tolerance and voltage ratings must be supplied. Then runs circuit_check. Returns the circuit inline or saves
    it to a new out_dir. Does not start KiCad or simulate.
    """
    document = _one(manifest_path, manifest, what="manifest")
    return api.circuit_import(document, workspace=workspace(), out=_optional(out_dir, what="out_dir", must_exist=False))


@mcp.tool(annotations=_READ_ONLY)
def partspec_circuit_check(circuit_path: str | None = None, circuit: dict[str, Any] | None = None) -> dict[str, Any]:
    """Check a partspec.circuit/v1 netlist by physical pin: unwired pins, no-connect pins, multiple driven
    outputs, and requirements same_net, separate_nets, capacitance_between (tolerance-adjusted minimum,
    fitted parts only) and voltage_rating. No simulator, KiCad process or hardware is used.
    """
    return api.circuit_check(_one(circuit_path, circuit, what="circuit"))


@mcp.tool(annotations=_READ_ONLY)
def partspec_quote_check(document_path: str, datasheet_path: str, expected_sha256: str | None = None) -> dict[str, Any]:
    """Prove that every {page, quote} citation in a JSON document (or engineering-log JSONL) is printed on that
    PDF page, using pdftotext -layout. A failed quote gets the page's own token order as a hint. not_run when
    pdftotext is missing.
    """
    return api.quote_check(
        _path(document_path, what="document_path", must_exist=True),
        _path(datasheet_path, what="datasheet_path", must_exist=True),
        expected_sha256=expected_sha256,
    )


@mcp.tool(annotations=_NEW_FILES)
def partspec_prepare(
    datasheet_path: str,
    out_dir: str,
    terms: list[str] | None = None,
    preview_limit: int = 24,
) -> dict[str, Any]:
    """Index ALL pages of a datasheet PDF (text files, topic hints for pinout, application circuit, electrical
    tables and package) and render up to preview_limit (0..32) pages into labeled contact sheets. out_dir must be new.
    """
    return api.prepare_datasheet(
        _path(datasheet_path, what="datasheet_path", must_exist=True),
        _path(out_dir, what="out_dir"),
        terms=terms,
        preview_limit=preview_limit,
    )


@mcp.tool(annotations=_NEW_FILES)
def partspec_read_pages(
    datasheet_path: str,
    pages: str,
    out_dir: str,
    dpi: int = 180,
    crop: list[float] | None = None,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Read up to 32 PDF pages in one call, e.g. pages='1,7-9'; saves images and full page text.
    crop is [left, top, right, bottom] in 0..1 page coordinates. out_dir must be new.
    """
    return api.read_datasheet_pages(
        _path(datasheet_path, what="datasheet_path", must_exist=True),
        pages,
        _path(out_dir, what="out_dir"),
        dpi=dpi,
        crop=crop,
        expected_sha256=expected_sha256,
    )


@mcp.tool(annotations=_READ_ONLY)
def partspec_erc_drc(
    schematic_path: str | None = None,
    pcb_path: str | None = None,
    schematic_parity: bool = False,
    library_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Run KiCad ERC (.kicad_sch) and/or DRC (.kicad_pcb) through kicad-cli with JSON reports. Errors fail,
    warnings warn, KiCad exclusions are counted. library_paths (.kicad_sym files or .pretty folders) are
    exported to SVG to prove KiCad loads them. Reported not_run, never pass, when kicad-cli is not installed.
    """
    return api.erc_drc(
        schematic=_optional(schematic_path, what="schematic_path"),
        pcb=_optional(pcb_path, what="pcb_path"),
        schematic_parity=schematic_parity,
        libraries=[_path(item, what="library_paths", must_exist=True) for item in library_paths or []],
    )


@mcp.tool(annotations=_NEW_FILES)
def partspec_log_append(
    kind: Literal["decision", "order", "observation"],
    fields: dict[str, Any],
    log_path: str = engineering_log.DEFAULT_NAME,
) -> dict[str, Any]:
    """Append one event to engineering-log.jsonl after validating the whole file. Objective facts only.

    decision fields: fact, basis (spec|datasheet_quote|calculation|simulation|measurement|model_claim_only),
    artifacts (paths in the log's directory, hashed now), commit?, origin?, source_ref?.
    order fields: decision_line, order_ref, units, process (pcb_smt|pcb_bare|3dp_fdm|3dp_sla|3dp_sls|cnc),
    params?, vendor?. observation fields: target_line, unit, measured, rework?, evidence?.
    Common optional fields: ts, domain (pcb|cad). Returns the new 1-based line number.
    """
    return api.log_append(_path(log_path, what="log_path"), kind, fields)


@mcp.tool(annotations=_READ_ONLY)
def partspec_log_verify(log_path: str = engineering_log.DEFAULT_NAME, check_files: bool = False) -> dict[str, Any]:
    """Verify engineering-log.jsonl: JSON per line, field rules, line references and unit ids; with check_files,
    also artifact hashes and evidence paths.
    """
    return api.log_verify(_path(log_path, what="log_path", must_exist=True), check_files=check_files)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
