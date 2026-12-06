"""Append-only engineering state log (``engineering-log.jsonl``).

One UTF-8 JSON object per line, addressed by its 1-based line number.  The line
format is shared verbatim with the sibling ``w23x0/cad`` tool, so a hardware
project with a PCB and an enclosure keeps one log.  Three kinds of event record
objective facts only:

- ``decision``: a design state (commit, artifact hashes) and the fact decided;
- ``order``: a JLCPCB order made from a decision, with the physical unit ids;
- ``observation``: what was measured or seen on one unit, and any rework.

Unknown fields are rejected: summaries, lessons and model self-evaluation do
not belong in this file.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, TypeGuard

from kicad_partspec.artifacts import parse_json, workspace_path
from kicad_partspec.findings import FAIL, WARN, Finding, counts, overall_status
from kicad_partspec.verify.quotes import sha256_of

DEFAULT_NAME = "engineering-log.jsonl"
MAX_LOG_BYTES = 64 * 1024 * 1024
DOMAINS = ("pcb", "cad")
KINDS = ("decision", "order", "observation")
BASES = ("spec", "datasheet_quote", "calculation", "simulation", "measurement", "model_claim_only")
ORIGINS = ("human_proposed", "agent_proposed_human_approved")
PROCESSES = ("pcb_smt", "pcb_bare", "3dp_fdm", "3dp_sla", "3dp_sls", "cnc")
_COMMON = ("ts", "domain", "kind")
_FIELDS = {
    "decision": (("commit", "artifacts", "fact", "basis"), ("origin", "source_ref")),
    "order": (("vendor", "process", "decision_line", "order_ref", "units", "params"), ()),
    "observation": (("target_line", "unit", "measured"), ("rework", "evidence")),
}
_COMMIT = re.compile(r"[0-9a-f]{7,40}")
_SHA256 = re.compile(r"[0-9a-f]{64}")


def parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _relative(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    return not PurePosixPath(value).is_absolute() and not PureWindowsPath(value).is_absolute()


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _line_number(value: Any) -> TypeGuard[int]:
    return not isinstance(value, bool) and isinstance(value, int) and value >= 1


def check_entry(entry: Any, line: int, previous: list[Any]) -> list[Finding]:
    """Problems of the entry on ``line`` given the parsed entries before it (``None`` for unreadable lines)."""
    findings: list[Finding] = []
    where = f"line {line}"

    def error(code: str, message: str, status: str = FAIL, **values: Any) -> None:
        findings.append(Finding(f"log.{code}", status, f"{where}: {message}", path=where, **values))

    if not isinstance(entry, dict):
        error("not_object", "each line must be one JSON object")
        return findings
    kind = entry.get("kind")
    if kind not in KINDS:
        error("kind", f"kind must be one of {', '.join(KINDS)}", actual=kind)
        return findings
    if parse_timestamp(entry.get("ts")) is None:
        error("ts", "ts must be an ISO-8601 time such as 2026-12-06T21:30:00+08:00", actual=entry.get("ts"))
    if entry.get("domain") not in DOMAINS:
        error("domain", f"domain must be one of {', '.join(DOMAINS)}", actual=entry.get("domain"))
    required, optional = _FIELDS[kind]
    for key in required:
        if key not in entry:
            error("missing_field", f"a {kind} needs {key}", expected=key)
    unknown = sorted(set(entry) - set(_COMMON) - set(required) - set(optional))
    if unknown:
        # A warning, not a failure, so lines another tool wrote with extra keys still verify (w23x0/cad keeps
        # unknown keys); append() still refuses to write them.
        error(
            "unknown_field",
            f"{', '.join(unknown)} are not {kind} fields; the log holds objective facts and "
            "pointers only, not summaries or commentary",
            WARN,
            actual=unknown,
        )

    def target(key: str, kinds: tuple[str, ...]) -> dict[str, Any] | None:
        number = entry.get(key)
        if key not in entry:
            return None
        if not _line_number(number) or number >= line:
            error("line_ref", f"{key} must be the 1-based number of an earlier line", actual=number)
            return None
        referenced = previous[number - 1]
        if not isinstance(referenced, dict) or referenced.get("kind") not in kinds:
            error("line_ref", f"{key} {number} must point to a {' or '.join(kinds)} event", actual=number)
            return None
        return referenced

    if kind == "decision":
        commit = entry.get("commit")
        if "commit" in entry and not (
            commit == "working-tree" or (isinstance(commit, str) and _COMMIT.fullmatch(commit))
        ):
            error("commit", 'commit must be a lowercase git hash (7-40 hex digits) or "working-tree"', actual=commit)
        artifacts = entry.get("artifacts")
        if "artifacts" in entry:
            if not isinstance(artifacts, list):
                error("artifacts", "artifacts must be a list of {path, sha256}")
            else:
                for index, item in enumerate(artifacts):
                    if (
                        not isinstance(item, dict)
                        or set(item) != {"path", "sha256"}
                        or not _relative(item["path"])
                        or not isinstance(item["sha256"], str)
                        or not _SHA256.fullmatch(item["sha256"])
                    ):
                        error(
                            "artifacts",
                            f"artifacts[{index}] must be {{path: relative path, sha256: 64 lowercase hex digits}}",
                            actual=item,
                        )
        if "fact" in entry and not _text(entry.get("fact")):
            error("fact", "fact must be a non-empty statement of what was decided")
        if "basis" in entry and entry.get("basis") not in BASES:
            error("basis", f"basis must be one of {', '.join(BASES)}", actual=entry.get("basis"))
        if "origin" in entry and entry.get("origin") not in ORIGINS:
            error("origin", f"origin must be one of {', '.join(ORIGINS)}", actual=entry.get("origin"))
        source = entry.get("source_ref")
        if "source_ref" in entry and not _text(source):
            if not isinstance(source, dict) or not source:
                error(
                    "source_ref",
                    "source_ref must be an object such as {tool, session_id, turns, excerpt_path} "
                    "or a datasheet {page, quote}, or a citation string",
                    actual=source,
                )
            elif ("page" in source or "quote" in source) and (
                not _line_number(source.get("page")) or not _text(source.get("quote"))
            ):
                error(
                    "source_ref",
                    "a datasheet source_ref needs an integer page >= 1 and a non-empty quote",
                    actual=source,
                )
    elif kind == "order":
        if "vendor" in entry and not _text(entry.get("vendor")):
            error("vendor", 'vendor must be a non-empty string such as "jlcpcb"')
        if "process" in entry and entry.get("process") not in PROCESSES:
            error("process", f"process must be one of {', '.join(PROCESSES)}", actual=entry.get("process"))
        target("decision_line", ("decision",))
        if "order_ref" in entry and not _text(entry.get("order_ref")):
            error("order_ref", "order_ref must be the non-empty order or batch identifier")
        units = entry.get("units")
        if "units" in entry:
            if (
                not isinstance(units, list)
                or not units
                or not all(_text(unit) for unit in units)
                or len(set(units)) != len(units)
            ):
                error("units", 'units must be a non-empty list of distinct unit ids such as ["revA-#1"]', actual=units)
            else:
                taken = {
                    unit
                    for item in previous
                    if isinstance(item, dict) and item.get("kind") == "order" and isinstance(item.get("units"), list)
                    for unit in item["units"]
                    if isinstance(unit, str)
                }
                reused = sorted(taken & set(units))
                if reused:
                    error(
                        "units",
                        f"unit ids {', '.join(reused)} already belong to an earlier order; give each "
                        "physical unit one id",
                        WARN,
                        actual=reused,
                    )
        if "params" in entry and not isinstance(entry.get("params"), dict):
            error("params", "params must be an object of order parameters")
    else:
        referenced = target("target_line", ("order", "decision"))
        unit = entry.get("unit")
        if "unit" in entry and not _text(unit):
            error("unit", 'unit must name the physical unit, such as "revA-#1"')
        elif (
            referenced is not None and referenced.get("kind") == "order" and unit not in (referenced.get("units") or [])
        ):
            error(
                "unit",
                f"unit {unit!r} is not one of the units of order line {entry['target_line']}",
                expected=referenced.get("units"),
                actual=unit,
            )
        measured = entry.get("measured")
        if "measured" in entry and (not isinstance(measured, dict) or not measured):
            error("measured", "measured must be a non-empty object of readings or observed facts")
        if "rework" in entry and not _text(entry.get("rework")):
            error("rework", "rework must be a non-empty description of the hand change, or be left out")
        evidence = entry.get("evidence")
        if "evidence" in entry and (not isinstance(evidence, list) or not all(_relative(item) for item in evidence)):
            error("evidence", "evidence must be a list of relative file paths", actual=evidence)
    return findings


def read_entries(path: Path) -> tuple[list[Any], list[Finding], bool]:
    """Parsed entries (``None`` for an unreadable line), findings, and whether the file ends with a newline."""
    findings: list[Finding] = []
    data = path.read_bytes()
    if len(data) > MAX_LOG_BYTES:
        raise ValueError(f"{path} is larger than {MAX_LOG_BYTES} bytes")
    if data.startswith(b"\xef\xbb\xbf"):
        findings.append(
            Finding(
                "log.encoding", FAIL, "line 1: the file starts with a UTF-8 byte order mark; remove it.", path="line 1"
            )
        )
        data = data[3:]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path} is not UTF-8: {exc}") from exc
    lines = text.split("\n")
    trailing = text.endswith("\n") or not text
    if lines and lines[-1] == "":
        lines.pop()
    entries: list[Any] = []
    for number, raw in enumerate(lines, start=1):
        if not raw.strip():
            findings.append(
                Finding(
                    "log.blank_line",
                    FAIL,
                    f"line {number}: blank line; every line is one event and "
                    "line numbers are addresses, so do not insert empty lines.",
                    path=f"line {number}",
                )
            )
            entries.append(None)
            continue
        try:
            entries.append(parse_json(raw.rstrip("\r")))
        except ValueError as exc:
            findings.append(Finding("log.json", FAIL, f"line {number}: not valid JSON ({exc}).", path=f"line {number}"))
            entries.append(None)
    return entries, findings, trailing


def verify(path: Path, *, check_files: bool = False) -> dict[str, Any]:
    """Check every line, every line reference and (optionally) that cited files still exist and match."""
    report: dict[str, Any] = {"schema": "partspec.engineering-log-report/v1", "file": str(path)}
    try:
        entries, findings, trailing = read_entries(path)
    except (OSError, ValueError) as exc:
        findings = [Finding("log.unreadable", FAIL, str(exc))]
        entries, trailing = [], True
    if not trailing:
        findings.append(
            Finding(
                "log.no_final_newline",
                WARN,
                f"line {len(entries)} has no final newline; the next append adds one.",
                path=f"line {len(entries)}",
            )
        )
    for number, entry in enumerate(entries, start=1):
        if entry is not None:
            findings.extend(check_entry(entry, number, entries[: number - 1]))
    if check_files:
        base = path.resolve().parent
        for number, entry in enumerate(entries, start=1):
            if not isinstance(entry, dict):
                continue
            for item in entry.get("artifacts") or [] if entry.get("kind") == "decision" else []:
                if not isinstance(item, dict) or not _relative(item.get("path")):
                    continue
                file = base / item["path"]
                if not file.is_file():
                    findings.append(
                        Finding(
                            "log.artifact_missing",
                            WARN,
                            f"line {number}: artifact {item['path']} is not in the project directory now.",
                            path=f"line {number}",
                        )
                    )
                elif sha256_of(file) != item.get("sha256"):
                    findings.append(
                        Finding(
                            "log.artifact_changed",
                            WARN,
                            f"line {number}: {item['path']} changed "
                            "since this decision; record a new decision for the new state.",
                            path=f"line {number}",
                        )
                    )
            for evidence in entry.get("evidence") or [] if entry.get("kind") == "observation" else []:
                if _relative(evidence) and not (base / evidence).is_file():
                    findings.append(
                        Finding(
                            "log.evidence_missing",
                            WARN,
                            f"line {number}: evidence {evidence} is not in the project directory.",
                            path=f"line {number}",
                        )
                    )
    kinds = {
        kind: sum(1 for entry in entries if isinstance(entry, dict) and entry.get("kind") == kind) for kind in KINDS
    }
    status = overall_status(findings, ran=bool(entries) or not findings)
    report.update(
        status=status,
        passed=status in ("pass", "warn"),
        lines=len(entries),
        kinds=kinds,
        counts=counts(findings),
        findings=[item.to_dict() for item in findings],
    )
    return report


def serialize(entry: dict[str, Any]) -> str:
    return json.dumps(entry, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def append(path: Path, entry: dict[str, Any]) -> dict[str, Any]:
    """Validate the existing log and the new entry, then append it as one line; never rewrite earlier lines."""
    entries: list[Any] = []
    trailing = True
    if path.exists():
        report = verify(path)
        if report["status"] == FAIL:
            return {
                **report,
                "appended": False,
                "error": "the existing log has failures; fix them before appending so line references stay valid",
            }
        entries, _, trailing = read_entries(path)
    line = len(entries) + 1
    problems = check_entry(entry, line, entries)
    if problems:
        return {
            "schema": "partspec.engineering-log-report/v1",
            "file": str(path),
            "status": FAIL,
            "passed": False,
            "appended": False,
            "findings": [item.to_dict() for item in problems],
        }
    text = ("" if trailing else "\n") + serialize(entry) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(descriptor, text.encode("utf-8"))
    finally:
        os.close(descriptor)
    return {
        "schema": "partspec.engineering-log-report/v1",
        "file": str(path),
        "status": "pass",
        "passed": True,
        "appended": True,
        "line": line,
        "entry": entry,
    }


def current_commit(directory: Path) -> str:
    """HEAD of the git work tree holding ``directory``, or ``working-tree`` when it is dirty or not under git."""
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=directory,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )
        dirty = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=directory,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "working-tree"
    commit = head.stdout.strip()
    if head.returncode or dirty.returncode or dirty.stdout.strip() or not _COMMIT.fullmatch(commit):
        return "working-tree"
    return commit


def decision(
    log: Path,
    *,
    fact: str,
    basis: str,
    artifacts: list[str] | None = None,
    commit: str | None = None,
    origin: str | None = None,
    source_ref: Any = None,
    ts: str | None = None,
    domain: str = "pcb",
) -> dict[str, Any]:
    """A decision entry; artifact paths are resolved inside the log's directory and hashed now."""
    base = log.resolve().parent
    listed = []
    for value in artifacts or []:
        file = workspace_path(base, value)
        listed.append({"path": file.relative_to(base).as_posix(), "sha256": sha256_of(file)})
    entry: dict[str, Any] = {
        "ts": ts or now(),
        "domain": domain,
        "kind": "decision",
        "commit": commit or current_commit(base),
        "artifacts": listed,
        "fact": fact,
        "basis": basis,
    }
    if origin is not None:
        entry["origin"] = origin
    if source_ref is not None:
        entry["source_ref"] = source_ref
    return entry


def order(
    *,
    decision_line: int,
    order_ref: str,
    units: list[str],
    process: str,
    params: Any = None,
    vendor: str = "jlcpcb",
    ts: str | None = None,
    domain: str = "pcb",
) -> dict[str, Any]:
    return {
        "ts": ts or now(),
        "domain": domain,
        "kind": "order",
        "vendor": vendor,
        "process": process,
        "decision_line": decision_line,
        "order_ref": order_ref,
        "units": units,
        "params": params if params is not None else {},
    }


def observation(
    *,
    target_line: int,
    unit: str,
    measured: Any,
    rework: str | None = None,
    evidence: list[str] | None = None,
    ts: str | None = None,
    domain: str = "pcb",
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "ts": ts or now(),
        "domain": domain,
        "kind": "observation",
        "target_line": target_line,
        "unit": unit,
        "measured": measured,
    }
    if rework is not None:
        entry["rework"] = rework
    if evidence:
        entry["evidence"] = evidence
    return entry
