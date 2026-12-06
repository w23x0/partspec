"""Operations shared by the CLI and the MCP server.

Each returns a JSON-ready report with ``status`` in ``pass | fail | warn |
not_run`` instead of raising on bad input, so callers (and agents) get every
problem in one pass.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from kicad_partspec import engineering_log
from kicad_partspec.artifacts import artifact_directory, content_hash, read_json, workspace_path, write_json
from kicad_partspec.findings import FAIL, Finding, counts, overall_status
from kicad_partspec.netlist import MAX_NETLIST_BYTES, Netlist, import_xml, parse_xml
from kicad_partspec.testability import Board

MAX_INPUT_BYTES = 16 * 1024 * 1024


def error_report(operation: str, error: Exception | str) -> dict[str, Any]:
    finding = Finding(f"{operation}.failed", FAIL, str(error))
    return {"status": FAIL, "passed": False, "counts": counts([finding]), "findings": [finding.to_dict()]}


def _read_bytes(path: Path, limit: int = MAX_INPUT_BYTES) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{path} is larger than {limit} bytes")
    return data


def _read_text(path: Path) -> str:
    return _read_bytes(path).decode("utf-8-sig")


def load_netlist(path: Path) -> tuple[Netlist | None, list[Finding]]:
    return parse_xml(_read_bytes(path, MAX_NETLIST_BYTES))


def prepare_datasheet(
    datasheet: Path,
    out: Path,
    *,
    terms: list[str] | None = None,
    preview_limit: int = 24,
) -> dict[str, Any]:
    from kicad_partspec.documents import prepare

    try:
        return {"status": "pass", **prepare(datasheet, out, terms=terms, preview_limit=preview_limit)}
    except (OSError, UnicodeError, ValueError, RuntimeError) as exc:
        return error_report("prepare", exc)


def read_datasheet_pages(
    datasheet: Path,
    pages: str,
    out: Path,
    *,
    dpi: int = 180,
    crop: list[float] | None = None,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    from kicad_partspec.documents import read_pages

    try:
        return {
            "status": "pass",
            **read_pages(datasheet, pages, out, dpi=dpi, crop=crop, expected_sha256=expected_sha256),
        }
    except (OSError, UnicodeError, ValueError, RuntimeError) as exc:
        return error_report("read_pages", exc)


def quote_check(document: Path, datasheet: Path, *, expected_sha256: str | None = None) -> dict[str, Any]:
    """Check every {page, quote} citation in a JSON or JSONL file against the PDF's printed text."""
    from kicad_partspec.verify.quotes import quote_check as run

    try:
        if document.suffix.lower() == ".jsonl":
            entries, problems, _ = engineering_log.read_entries(document)
            if problems:
                return {
                    "schema": "partspec.quote-check/v1",
                    "status": FAIL,
                    "passed": False,
                    "findings": [item.to_dict() for item in problems],
                }
            data: Any = {f"line{number}": entry for number, entry in enumerate(entries, start=1)}
        else:
            data = read_json(document)
    except (OSError, UnicodeError, ValueError) as exc:
        return error_report("quote_check", exc)
    return run(data, datasheet, expected_sha256=expected_sha256)


def circuit_check(data: Any) -> dict[str, Any]:
    from kicad_partspec.circuit import check_circuit

    return check_circuit(data)


def circuit_import(manifest: Any, *, workspace: Path, out: Path | None = None) -> dict[str, Any]:
    """Bind an exported KiCad XML netlist to pin tables and explicit passive metadata, then check it."""
    try:
        if not isinstance(manifest, dict) or manifest.get("schema") != "partspec.circuit-import/v1":
            raise ValueError("use a partspec.circuit-import/v1 manifest with netlist_path and bindings")
        netlist_path, bindings = manifest.get("netlist_path"), manifest.get("bindings")
        if not isinstance(netlist_path, str) or not netlist_path.strip() or not isinstance(bindings, dict):
            raise ValueError(
                "netlist_path must name an exported XML file; bindings must be an object keyed by reference"
            )
        source = workspace_path(workspace, netlist_path)
        xml = _read_bytes(source, MAX_NETLIST_BYTES)
        tables: dict[str, Any] = {}
        documents: dict[Path, Any] = {}
        for ref, binding in bindings.items():
            if isinstance(binding, dict) and "pins_path" in binding:
                if not isinstance(binding["pins_path"], str) or not binding["pins_path"].strip():
                    raise ValueError(f"{ref}.pins_path must be a non-empty path inside the workspace")
                path = workspace_path(workspace, binding["pins_path"])
                if path not in documents:
                    documents[path] = read_json(path)
                tables[ref] = documents[path]
        circuit, findings = import_xml(
            xml,
            bindings,
            tables,
            requirements=manifest.get("requirements"),
            unconnected=manifest.get("unconnected"),
        )
        checks = None
        if circuit is not None:
            circuit["imported_from"].update(
                file=str(source),
                bindings_sha256=content_hash(manifest),
                pin_table_hashes={ref: content_hash(table) for ref, table in tables.items()},
            )
            checks = circuit_check(circuit)
            findings.extend(Finding(**finding) for finding in checks["findings"])
        status = overall_status(findings, ran=circuit is not None)
        report: dict[str, Any] = {
            "schema": "partspec.circuit-import-report/v1",
            "status": status,
            "passed": status in ("pass", "warn"),
            "counts": counts(findings),
            "findings": [item.to_dict() for item in findings],
            "circuit_emitted": circuit is not None,
            "coverage": checks["coverage"] if checks else {"connectivity": "not_run", "simulation": "not_run"},
            "requirements": checks["requirements"] if checks else [],
        }
        if out is None:
            report["circuit"] = circuit
        else:
            destination = workspace_path(workspace, str(out))
            names = ["import.json", "bindings.json"]
            if circuit is not None:
                names += ["circuit.json", "netlist.xml"]
            report["files"] = [str(destination / name) for name in names]
            with artifact_directory(destination) as staging:
                write_json(staging / "import.json", report)
                write_json(staging / "bindings.json", manifest)
                if circuit is not None:
                    write_json(staging / "circuit.json", circuit)
                    (staging / "netlist.xml").write_bytes(xml)
        return report
    except (OSError, UnicodeError, ValueError, RuntimeError) as exc:
        return error_report("circuit_import", exc)


def jlc_check(bom: Path, cpl: Path, *, netlist: Path | None = None) -> dict[str, Any]:
    """Static pre-order checks of the JLCPCB BOM and CPL, cross-checked with the netlist when given."""
    from kicad_partspec.jlc import jlc_check as run

    try:
        parsed = None
        if netlist is not None:
            parsed, problems = load_netlist(netlist)
            if parsed is None:
                return {
                    "schema": "partspec.jlc-check/v1",
                    "status": FAIL,
                    "passed": False,
                    "counts": counts(problems),
                    "findings": [item.to_dict() for item in problems],
                }
        report = run(_read_text(bom), _read_text(cpl), parsed)
    except (OSError, UnicodeError, ValueError) as exc:
        return error_report("jlc_check", exc)
    report["files"] = {"bom": str(bom), "cpl": str(cpl), "netlist": str(netlist) if netlist else None}
    return report


def testability_check(
    config: Any,
    *,
    netlist: Path | None = None,
    circuit: Path | None = None,
    sheet_out: Path | None = None,
    markdown_out: Path | None = None,
) -> dict[str, Any]:
    """Probe access for declared nets plus a bring-up sheet; writes the sheet only to new files."""
    from kicad_partspec.testability import sheet_markdown
    from kicad_partspec.testability import testability_check as run

    try:
        if (netlist is None) == (circuit is None):
            raise ValueError("pass exactly one of a KiCad XML netlist or an imported circuit JSON")
        if netlist is not None:
            parsed, problems = load_netlist(netlist)
            if parsed is None:
                return {
                    "schema": "partspec.testability-check/v1",
                    "status": FAIL,
                    "passed": False,
                    "counts": counts(problems),
                    "findings": [item.to_dict() for item in problems],
                }
            board = Board.from_netlist(parsed)
        else:
            assert circuit is not None
            imported, problems = Board.from_circuit(read_json(circuit))
            if imported is None:
                return {
                    "schema": "partspec.testability-check/v1",
                    "status": FAIL,
                    "passed": False,
                    "counts": counts(problems),
                    "findings": [item.to_dict() for item in problems],
                }
            board = imported
        report = run(config, board)
        sheet = report.get("sheet")
        written = []
        for target in (sheet_out, markdown_out):
            if target is not None and target.exists():
                raise FileExistsError(f"{target} already exists; choose a new file to keep earlier sheets")
        if sheet is not None and sheet_out is not None:
            write_json(sheet_out, sheet)
            written.append(str(sheet_out))
        if sheet is not None and markdown_out is not None:
            markdown_out.write_text(sheet_markdown(sheet), encoding="utf-8")
            written.append(str(markdown_out))
        if written:
            report["files"] = written
        return report
    except (OSError, UnicodeError, ValueError) as exc:
        return error_report("testability_check", exc)


def erc_drc(
    *,
    schematic: Path | None = None,
    pcb: Path | None = None,
    schematic_parity: bool = False,
    libraries: list[Path] | None = None,
) -> dict[str, Any]:
    """KiCad ERC, DRC and library loading through kicad-cli; not_run when kicad-cli is absent."""
    from kicad_partspec.verify.kicad_checks import run_drc, run_erc, run_library_load

    if schematic is None and pcb is None and not libraries:
        return error_report("erc_drc", "pass a .kicad_sch for ERC, a .kicad_pcb for DRC, or a library to load")
    try:
        checks = []
        if schematic is not None:
            checks.append(run_erc(schematic))
        if pcb is not None:
            checks.append(run_drc(pcb, schematic_parity=schematic_parity))
        checks.extend(run_library_load(library) for library in libraries or [])
    except (OSError, ValueError, RuntimeError) as exc:
        return error_report("erc_drc", exc)
    statuses = [check["status"] for check in checks]
    if FAIL in statuses:
        status = FAIL
    elif all(item == "not_run" for item in statuses):
        status = "not_run"
    elif "warn" in statuses or "not_run" in statuses:
        status = "warn"
    else:
        status = "pass"
    return {"schema": "partspec.erc-drc/v1", "status": status, "passed": status in ("pass", "warn"), "checks": checks}


def log_verify(path: Path, *, check_files: bool = False) -> dict[str, Any]:
    return engineering_log.verify(path, check_files=check_files)


def log_append(path: Path, kind: str, fields: dict[str, Any]) -> dict[str, Any]:
    """Build an entry of ``kind`` from keyword fields and append it to the log."""
    try:
        if kind == "decision":
            entry = engineering_log.decision(path, **fields)
        elif kind == "order":
            entry = engineering_log.order(**fields)
        elif kind == "observation":
            entry = engineering_log.observation(**fields)
        else:
            raise ValueError(f"kind must be one of {', '.join(engineering_log.KINDS)}")
    except TypeError as exc:
        return error_report("log", f"wrong fields for a {kind}: {exc}")
    except (OSError, ValueError) as exc:
        return error_report("log", exc)
    return engineering_log.append(path, entry)
