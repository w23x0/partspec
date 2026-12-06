"""KiCad's own ERC and DRC, run headless through ``kicad-cli`` with JSON reports.

When ``kicad-cli`` is not on PATH the check is reported ``not_run``; it is never
reported as passing.  Errors become ``fail`` findings, warnings ``warn``;
violations the project excluded in KiCad are counted but not reported.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from kicad_partspec import config
from kicad_partspec.findings import FAIL, NOT_RUN, WARN, Finding, overall_status
from kicad_partspec.kicad import cli

_TIMEOUT = 600
_SEVERITY = {"error": FAIL, "warning": WARN}


def cli_available() -> tuple[bool, str]:
    try:
        version = cli.kicad_cli_version()
    except RuntimeError as exc:
        return False, str(exc)
    if version["exitCode"] != 0:
        return False, f"kicad-cli --version exited {version['exitCode']}"
    return True, str(version["version"])


def violation_findings(prefix: str, violations: Any, *, source: str) -> tuple[list[Finding], int]:
    """Findings for KiCad JSON violations; returns (findings, excluded_count)."""
    findings: list[Finding] = []
    excluded = 0
    for violation in violations if isinstance(violations, list) else []:
        if not isinstance(violation, dict):
            continue
        severity = str(violation.get("severity", "error")).lower()
        status = _SEVERITY.get(severity)
        if status is None:
            excluded += 1
            continue
        raw_items = violation.get("items")
        items: list[Any] = raw_items if isinstance(raw_items, list) else []
        where = [
            str(item.get("description", "")) for item in items if isinstance(item, dict) and item.get("description")
        ]
        kind = str(violation.get("type") or "unknown")
        description = str(violation.get("description") or kind)
        findings.append(
            Finding(
                f"{prefix}.{kind}",
                status,
                f"{description}" + (f" ({'; '.join(where)})" if where else "") + f"; fix it in {source} and re-run.",
                path=source,
                refs=where,
            )
        )
    return findings, excluded


def _run(kind: str, target: Path, extra: list[str]) -> dict[str, Any]:
    report: dict[str, Any] = {"check": kind, "file": str(target)}
    findings: list[Finding] = []

    def finish(ran: bool) -> dict[str, Any]:
        report["status"] = overall_status(findings, ran=ran)
        report["findings"] = [item.to_dict() for item in findings]
        return report

    if not target.is_file():
        findings.append(Finding(f"{kind}.input", FAIL, f"{target} does not exist; pass the KiCad file to check."))
        return finish(False)
    available, detail = cli_available()
    if not available:
        findings.append(
            Finding(f"{kind}.unavailable", NOT_RUN, f"{detail}; install KiCad 8 or later to run {kind.upper()}.")
        )
        return finish(False)
    report["kicad_cli"] = detail
    subcommand = ["sch", "erc"] if kind == "erc" else ["pcb", "drc"]
    with tempfile.TemporaryDirectory(prefix=f"partspec-{kind}-") as temporary:
        output = Path(temporary) / f"{kind}.json"
        result = cli.run_cli(
            [
                cli.CLI_COMMAND,
                *subcommand,
                "--format",
                "json",
                "--severity-all",
                "--units",
                "mm",
                *extra,
                "--output",
                str(output),
                str(target),
            ],
            timeout=config.cli_timeout("PARTSPEC_CLI_TIMEOUT", _TIMEOUT, maximum=3600),
        )
        text = output.read_text(encoding="utf-8", errors="replace") if output.is_file() else ""
    if not text:
        message = cli.bounded_output(result.stderr or result.stdout, "output").strip()
        findings.append(
            Finding(
                f"{kind}.cli_failed",
                FAIL,
                f"kicad-cli {' '.join(subcommand)} wrote no report (exit {result.returncode}): "
                f"{message or 'no message'}.",
                actual=result.returncode,
            )
        )
        return finish(False)
    try:
        data = json.loads(text)
    except ValueError as exc:
        findings.append(Finding(f"{kind}.report_invalid", FAIL, f"kicad-cli wrote an unreadable JSON report: {exc}."))
        return finish(False)
    report["kicad_version"] = data.get("kicad_version")
    excluded = 0
    if kind == "erc":
        for sheet in data.get("sheets") or []:
            if isinstance(sheet, dict):
                found, skipped = violation_findings(
                    "erc", sheet.get("violations"), source=f"{target.name} sheet {sheet.get('path', '/')}"
                )
                findings.extend(found)
                excluded += skipped
    else:
        for key, prefix in (
            ("violations", "drc"),
            ("unconnected_items", "drc.unconnected"),
            ("schematic_parity", "drc.parity"),
        ):
            found, skipped = violation_findings(prefix, data.get(key), source=target.name)
            findings.extend(found)
            excluded += skipped
    report["excluded"] = excluded
    return finish(True)


def run_erc(schematic: Path) -> dict[str, Any]:
    return _run("erc", schematic, [])


def run_drc(pcb: Path, *, schematic_parity: bool = False) -> dict[str, Any]:
    return _run("drc", pcb, ["--schematic-parity"] if schematic_parity else [])


def run_library_load(library: Path) -> dict[str, Any]:
    """Export a ``.kicad_sym`` file or ``.pretty`` folder to SVG; success proves KiCad can load it."""
    report: dict[str, Any] = {"check": "library_load", "file": str(library)}
    findings: list[Finding] = []

    def finish(ran: bool) -> dict[str, Any]:
        report["status"] = overall_status(findings, ran=ran)
        report["findings"] = [item.to_dict() for item in findings]
        return report

    if library.suffix == ".kicad_sym" and library.is_file():
        subcommand = ["sym", "export", "svg"]
    elif library.suffix == ".pretty" and library.is_dir():
        subcommand = ["fp", "export", "svg"]
    else:
        findings.append(Finding("library.input", FAIL, f"{library} is not a .kicad_sym file or a .pretty folder."))
        return finish(False)
    available, detail = cli_available()
    if not available:
        findings.append(Finding("library.unavailable", NOT_RUN, f"{detail}; install KiCad 8 or later to load it."))
        return finish(False)
    report["kicad_cli"] = detail
    with tempfile.TemporaryDirectory(prefix="partspec-svg-") as temporary:
        result = cli.run_cli(
            [cli.CLI_COMMAND, *subcommand, "-o", temporary, str(library)],
            timeout=config.cli_timeout("PARTSPEC_CLI_TIMEOUT", _TIMEOUT, maximum=3600),
        )
        exported = sorted(path.stem for path in Path(temporary).glob("*.svg"))
    report["exported"] = exported
    if result.returncode != 0 or not exported:
        message = cli.bounded_output(result.stderr or result.stdout, "output").strip()
        findings.append(
            Finding(
                "library.load_failed",
                FAIL,
                f"kicad-cli could not load {library.name} (exit {result.returncode}): "
                f"{message or 'nothing was exported'}.",
                actual=result.returncode,
            )
        )
    return finish(True)
