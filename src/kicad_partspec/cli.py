"""Command line entry point: ``kicad-partspec <command>``.

Every command prints one JSON report on stdout.  Exit code 0 means no ``fail``
finding (warnings may be present), 1 means a check failed or could not run,
2 means an input file could not be read.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from kicad_partspec import __version__, api, engineering_log
from kicad_partspec.artifacts import parse_json, read_json

_READ_FAILED = object()


def _read_json(path: Path) -> Any:
    try:
        return read_json(path)
    except (OSError, UnicodeError) as exc:
        print(json.dumps({"status": "fail", "passed": False, "error": f"cannot read {path}: {exc}"}), file=sys.stderr)
    except ValueError as exc:
        print(
            json.dumps({"status": "fail", "passed": False, "error": f"{path} is not valid JSON: {exc}"}),
            file=sys.stderr,
        )
    return _READ_FAILED


def _missing(*paths: Path | None) -> bool:
    """Report the first input file that does not exist (exit code 2)."""
    for path in paths:
        if path is not None and not path.is_file():
            print(
                json.dumps({"status": "fail", "passed": False, "error": f"cannot read {path}: no such file"}),
                file=sys.stderr,
            )
            return True
    return False


def _json_argument(text: str) -> Any:
    try:
        return parse_json(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not valid JSON: {exc}") from exc


def _emit(report: dict[str, Any]) -> int:
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("passed") else 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kicad-partspec", description="Deterministic KiCad + JLCPCB checks and an append-only engineering log."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    imported = sub.add_parser("circuit-import", help="bind an exported KiCad XML netlist to pin tables and check it")
    imported.add_argument("manifest", type=Path, help="partspec.circuit-import/v1 JSON")
    imported.add_argument("--workspace", type=Path, help="path boundary; defaults to the manifest directory")
    imported.add_argument("--out", type=Path, help="new directory inside the workspace; otherwise print the circuit")

    circuit = sub.add_parser("circuit-check", help="check physical-pin nets and explicit circuit requirements")
    circuit.add_argument("circuit", type=Path, help="partspec.circuit/v1 JSON")

    jlc = sub.add_parser("jlc-check", help="static checks of a JLCPCB SMT BOM + CPL before ordering")
    jlc.add_argument("--bom", type=Path, required=True, help="JLCPCB BOM CSV")
    jlc.add_argument("--cpl", type=Path, required=True, help="JLCPCB CPL (pick-and-place) CSV")
    jlc.add_argument("--netlist", type=Path, help="KiCad XML netlist of the same design, for three-way checks")

    test = sub.add_parser("testability-check", help="test-point coverage and a bring-up measurement sheet")
    test.add_argument("config", type=Path, help="partspec.testability/v1 JSON: ground, rails, signals")
    source = test.add_mutually_exclusive_group(required=True)
    source.add_argument("--netlist", type=Path, help="KiCad XML netlist")
    source.add_argument("--circuit", type=Path, help="partspec.circuit/v1 JSON from circuit-import")
    test.add_argument("--sheet-out", type=Path, help="new file for the bring-up sheet JSON (to fill in and log)")
    test.add_argument("--markdown-out", type=Path, help="new file for the bring-up sheet as Markdown")

    quote = sub.add_parser("quote-check", help="verify that every {page, quote} citation is printed on its PDF page")
    quote.add_argument("document", type=Path, help="JSON (pin table, any document) or engineering-log JSONL")
    quote.add_argument("--pdf", type=Path, required=True, help="the datasheet PDF")
    quote.add_argument("--sha256", help="expected PDF SHA-256; refuse any other file")

    prepare = sub.add_parser("prepare", help="index every PDF page and render a bounded visual overview")
    prepare.add_argument("datasheet", type=Path)
    prepare.add_argument("--out", type=Path, required=True, help="new directory for the page inventory")
    prepare.add_argument("--term", action="append", default=[], help="part number or keyword; repeat as needed")
    prepare.add_argument("--preview-limit", type=int, default=24, help="0..32 previews; 0 only indexes text")

    pages = sub.add_parser("read-pages", help="read up to 32 PDF pages as text plus images, optionally cropped")
    pages.add_argument("datasheet", type=Path)
    pages.add_argument("--pages", required=True, help="PDF page indexes, for example 1,7-9,12")
    pages.add_argument("--out", type=Path, required=True, help="new directory for the selected pages")
    pages.add_argument("--dpi", type=int, default=180)
    pages.add_argument("--crop", type=float, nargs=4, metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"))
    pages.add_argument("--sha256", help="expected PDF hash from prepare")

    kicad = sub.add_parser("erc-drc", help="run KiCad ERC/DRC through kicad-cli (not_run when it is absent)")
    kicad.add_argument("--schematic", type=Path, help=".kicad_sch for ERC")
    kicad.add_argument("--pcb", type=Path, help=".kicad_pcb for DRC")
    kicad.add_argument("--schematic-parity", action="store_true", help="also compare the board with the schematic")
    kicad.add_argument(
        "--library",
        type=Path,
        action="append",
        default=[],
        help=".kicad_sym file or .pretty folder that KiCad must load; repeat as needed",
    )

    log = sub.add_parser("log", help="append to or verify engineering-log.jsonl")
    log_sub = log.add_subparsers(dest="log_command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--log",
        type=Path,
        default=Path(engineering_log.DEFAULT_NAME),
        help=f"log file (default: ./{engineering_log.DEFAULT_NAME})",
    )
    common.add_argument("--ts", help="ISO-8601 time; defaults to now with the local offset")
    common.add_argument("--domain", choices=engineering_log.DOMAINS, default="pcb")

    decision = log_sub.add_parser("add-decision", parents=[common], help="record a design decision")
    decision.add_argument("--fact", required=True, help="the objective engineering fact decided")
    decision.add_argument("--basis", required=True, choices=engineering_log.BASES)
    decision.add_argument("--artifact", action="append", default=[], help="file in the project directory to hash")
    decision.add_argument("--commit", help='git hash or "working-tree"; detected from git by default')
    decision.add_argument("--origin", choices=engineering_log.ORIGINS)
    decision.add_argument(
        "--source-ref", type=_json_argument, help="JSON pointer to the conversation or datasheet quote"
    )

    order = log_sub.add_parser("add-order", parents=[common], help="record a JLCPCB order of a decision")
    order.add_argument("--decision-line", type=int, required=True)
    order.add_argument("--order-ref", required=True)
    order.add_argument("--unit", action="append", required=True, help="physical unit id; repeat per board")
    order.add_argument("--process", required=True, choices=engineering_log.PROCESSES)
    order.add_argument("--vendor", default="jlcpcb")
    order.add_argument("--params", type=_json_argument, default={}, help="JSON object of order parameters")

    obs = log_sub.add_parser("add-obs", parents=[common], help="record a measurement or observation on one unit")
    obs.add_argument("--target-line", type=int, required=True, help="order (or decision) line observed")
    obs.add_argument("--unit", required=True)
    readings = obs.add_mutually_exclusive_group(required=True)
    readings.add_argument("--measured", type=_json_argument, help="JSON object of readings")
    readings.add_argument("--sheet", type=Path, help="bring-up sheet JSON with measured values filled in")
    obs.add_argument("--rework", help="hand change made to this unit")
    obs.add_argument("--evidence", action="append", default=[], help="relative path of a photo, capture or log")

    verify = log_sub.add_parser("verify", help="check lines, line references and field rules")
    verify.add_argument("--log", type=Path, default=Path(engineering_log.DEFAULT_NAME))
    verify.add_argument("--check-files", action="store_true", help="also check artifact hashes and evidence files")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "circuit-import":
        data = _read_json(args.manifest)
        if data is _READ_FAILED:
            return 2
        return _emit(api.circuit_import(data, workspace=args.workspace or args.manifest.resolve().parent, out=args.out))
    if args.command == "circuit-check":
        data = _read_json(args.circuit)
        return 2 if data is _READ_FAILED else _emit(api.circuit_check(data))
    if args.command == "jlc-check":
        if _missing(args.bom, args.cpl, args.netlist):
            return 2
        return _emit(api.jlc_check(args.bom, args.cpl, netlist=args.netlist))
    if args.command == "testability-check":
        data = _read_json(args.config)
        if data is _READ_FAILED or _missing(args.netlist, args.circuit):
            return 2
        return _emit(
            api.testability_check(
                data,
                netlist=args.netlist,
                circuit=args.circuit,
                sheet_out=args.sheet_out,
                markdown_out=args.markdown_out,
            )
        )
    if args.command == "quote-check":
        if _missing(args.document, args.pdf):
            return 2
        return _emit(api.quote_check(args.document, args.pdf, expected_sha256=args.sha256))
    if args.command == "prepare":
        return _emit(api.prepare_datasheet(args.datasheet, args.out, terms=args.term, preview_limit=args.preview_limit))
    if args.command == "read-pages":
        return _emit(
            api.read_datasheet_pages(
                args.datasheet, args.pages, args.out, dpi=args.dpi, crop=args.crop, expected_sha256=args.sha256
            )
        )
    if args.command == "erc-drc":
        return _emit(
            api.erc_drc(
                schematic=args.schematic, pcb=args.pcb, schematic_parity=args.schematic_parity, libraries=args.library
            )
        )
    return _log(args)


def _log(args: argparse.Namespace) -> int:
    if args.log_command == "verify":
        return _emit(api.log_verify(args.log, check_files=args.check_files))
    base = {"ts": args.ts, "domain": args.domain}
    if args.log_command == "add-decision":
        return _emit(
            api.log_append(
                args.log,
                "decision",
                {
                    **base,
                    "fact": args.fact,
                    "basis": args.basis,
                    "artifacts": args.artifact,
                    "commit": args.commit,
                    "origin": args.origin,
                    "source_ref": args.source_ref,
                },
            )
        )
    if args.log_command == "add-order":
        return _emit(
            api.log_append(
                args.log,
                "order",
                {
                    **base,
                    "decision_line": args.decision_line,
                    "order_ref": args.order_ref,
                    "units": args.unit,
                    "process": args.process,
                    "vendor": args.vendor,
                    "params": args.params,
                },
            )
        )
    measured = args.measured
    if args.sheet is not None:
        from kicad_partspec.testability import sheet_readings

        sheet = _read_json(args.sheet)
        if sheet is _READ_FAILED:
            return 2
        try:
            measured = sheet_readings(sheet)
        except ValueError as exc:
            return _emit(api.error_report("log", exc))
    return _emit(
        api.log_append(
            args.log,
            "observation",
            {
                **base,
                "target_line": args.target_line,
                "unit": args.unit,
                "measured": measured,
                "rework": args.rework,
                "evidence": args.evidence,
            },
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
