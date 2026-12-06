"""Machine-readable check results shared by every command.

Every report separates ``pass | fail | warn | not_run``.  A check that did not
run (missing tool, missing input) is ``not_run``; it is never reported as
``pass``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Any

PASS = "pass"
WARN = "warn"
FAIL = "fail"
NOT_RUN = "not_run"
STATUSES = (PASS, FAIL, WARN, NOT_RUN)


@dataclass(frozen=True)
class Finding:
    """One check outcome.

    ``message`` says how to fix the problem, because an agent reads it to decide
    its next edit.  ``path`` points at the offending record (a reference
    designator, a JSON path, a CSV row or a log line).
    """

    id: str
    status: str
    message: str
    path: str = ""
    expected: Any = None
    actual: Any = None
    refs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {key: value for key, value in asdict(self).items() if value not in (None, "", [])}


def failed(findings: Iterable[Finding]) -> bool:
    return any(item.status == FAIL for item in findings)


def overall_status(findings: Iterable[Finding], *, ran: bool = True) -> str:
    """Collapse findings into one status; ``ran=False`` means the check itself did not execute.

    A failure always wins: invalid input is reported as ``fail`` even when the check could not start.
    """
    statuses = {item.status for item in findings}
    if FAIL in statuses:
        return FAIL
    if not ran:
        return NOT_RUN
    if WARN in statuses or NOT_RUN in statuses:
        return WARN
    return PASS


def counts(findings: Iterable[Finding]) -> dict[str, int]:
    result = {status: 0 for status in (FAIL, WARN, NOT_RUN)}
    for item in findings:
        if item.status in result:
            result[item.status] += 1
    return result
