"""engineering-log.jsonl: strict fields, 1-based line references, append-only writes."""

import json
import shutil

from conftest import EXAMPLES
from kicad_partspec import engineering_log as log


def _ids(report):
    return {finding["id"] for finding in report["findings"]}


def _copy(tmp_path):
    shutil.copy(EXAMPLES / "engineering-log.jsonl", tmp_path / "engineering-log.jsonl")
    shutil.copy(EXAMPLES / "board.net", tmp_path / "board.net")
    return tmp_path / "engineering-log.jsonl"


def test_example_log_is_valid_and_its_artifact_hash_matches(tmp_path):
    path = _copy(tmp_path)
    report = log.verify(path, check_files=True)
    assert report["status"] == "pass" and report["lines"] == 3
    assert report["kinds"] == {"decision": 1, "order": 1, "observation": 1}
    (tmp_path / "board.net").write_text("changed")
    assert _ids(log.verify(path, check_files=True)) == {"log.artifact_changed"}
    assert log.verify(path)["status"] == "pass"  # files are only checked on request


def test_append_writes_one_compact_line_and_never_rewrites(tmp_path):
    path = _copy(tmp_path)
    before = path.read_bytes()
    entry = log.observation(
        target_line=2, unit="revA-#2", measured={"rail_3v3_v": 3.28}, rework="R5 补焊", ts="2026-12-10T09:00:00+08:00"
    )
    result = log.append(path, entry)
    assert result["appended"] and result["line"] == 4
    after = path.read_bytes()
    assert after.startswith(before)
    last = after.decode().splitlines()[-1]
    assert last == json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
    assert "补焊" in last  # not escaped
    assert log.verify(path)["lines"] == 4


def test_bad_entries_are_rejected_before_writing(tmp_path):
    path = _copy(tmp_path)
    before = path.read_bytes()
    cases = [
        (log.observation(target_line=9, unit="revA-#1", measured={"x": 1}), "log.line_ref"),
        (
            log.observation(target_line=1, unit="revA-#1", measured={"x": 1})
            | {"kind": "observation", "target_line": 3},
            "log.line_ref",
        ),
        (log.observation(target_line=2, unit="revB-#1", measured={"x": 1}), "log.unit"),
        (log.order(decision_line=1, order_ref="X", units=["revA-#1"], process="pcb_smt"), "log.units"),
        (log.order(decision_line=1, order_ref="X", units=["u"], process="laser"), "log.process"),
        (
            {**log.order(decision_line=1, order_ref="X", units=["u"], process="cnc"), "summary": "went well"},
            "log.unknown_field",
        ),
        (log.decision(path, fact="x", basis="vibes", commit="abc1234"), "log.basis"),
        (log.decision(path, fact="x", basis="spec", commit="HEAD"), "log.commit"),
        (
            log.decision(path, fact="x", basis="datasheet_quote", commit="abc1234", source_ref={"page": 0}),
            "log.source_ref",
        ),
        ({**log.decision(path, fact="x", basis="spec", commit="abc1234"), "ts": "yesterday"}, "log.ts"),
        ({**log.decision(path, fact="x", basis="spec", commit="abc1234"), "domain": "firmware"}, "log.domain"),
    ]
    for entry, expected in cases:
        result = log.append(path, entry)
        assert not result["appended"], expected
        assert expected in _ids(result), (expected, result["findings"])
    assert path.read_bytes() == before


def test_decision_hashes_artifacts_inside_the_log_directory(tmp_path):
    path = _copy(tmp_path)
    entry = log.decision(
        path,
        fact="改用 0805",
        basis="calculation",
        artifacts=["board.net"],
        commit="working-tree",
        origin="human_proposed",
        domain="pcb",
    )
    assert entry["artifacts"][0]["path"] == "board.net" and len(entry["artifacts"][0]["sha256"]) == 64
    assert log.append(path, entry)["line"] == 4
    try:
        log.decision(path, fact="x", basis="spec", artifacts=["../outside"])
    except ValueError:
        pass
    else:
        raise AssertionError("artifacts outside the log directory must be refused")


def test_broken_files_fail_and_block_appends(tmp_path):
    path = tmp_path / "engineering-log.jsonl"
    lines = (EXAMPLES / "engineering-log.jsonl").read_text().splitlines()
    path.write_text(lines[0] + "\n\n" + lines[1] + "\n{oops\n")
    report = log.verify(path)
    assert report["status"] == "fail"
    assert {"log.blank_line", "log.json"} <= _ids(report)
    result = log.append(path, log.order(decision_line=1, order_ref="Y", units=["z"], process="pcb_bare"))
    assert not result["appended"]
    path.write_bytes(b"\xef\xbb\xbf" + lines[0].encode())
    assert {"log.encoding", "log.no_final_newline"} <= _ids(log.verify(path))


def test_missing_final_newline_is_repaired_by_the_next_append(tmp_path):
    path = tmp_path / "engineering-log.jsonl"
    path.write_text((EXAMPLES / "engineering-log.jsonl").read_text().splitlines()[0])
    assert log.verify(path)["status"] == "warn"
    entry = log.order(
        decision_line=1, order_ref="SMT-2", units=["revB-#1"], process="pcb_smt", ts="2026-12-11T10:00:00Z"
    )
    assert log.append(path, entry)["line"] == 2
    assert log.verify(path)["status"] == "pass"
    assert log.parse_timestamp("2026-12-11T10:00:00Z") is not None


def test_new_log_starts_at_line_one_and_cad_processes_are_accepted(tmp_path):
    path = tmp_path / "sub" / "engineering-log.jsonl"
    path.parent.mkdir()
    first = log.decision(path, fact="外壳壁厚 2 mm", basis="spec", commit="working-tree", domain="cad")
    assert log.append(path, first)["line"] == 1
    order = log.order(
        decision_line=1, order_ref="case-v1", units=["case-v1-#1"], process="3dp_fdm", vendor="bambu", domain="cad"
    )
    assert log.append(path, order)["line"] == 2
    assert set(log.PROCESSES) >= {"pcb_smt", "pcb_bare", "3dp_fdm", "3dp_sla", "cnc"}


def test_lines_written_by_w23x0_cad_verify_here(tmp_path):
    """The same line format as cad-tool's englog: UTC Z times, relpath artifacts, 3dp_sls, extra keys tolerated."""
    digest = "a" * 64
    lines = [
        {
            "ts": "2026-12-06T14:00:00Z",
            "domain": "cad",
            "kind": "decision",
            "commit": "working-tree",
            "artifacts": [{"path": "../out/rev1/case.step", "sha256": digest}],
            "fact": "壁厚 2.0 mm",
            "basis": "calculation",
            "source_ref": "spec.md#wall",
        },
        {
            "ts": "2026-12-06T14:05:00Z",
            "domain": "cad",
            "kind": "order",
            "vendor": "jlcpcb",
            "process": "3dp_sls",
            "decision_line": 1,
            "order_ref": "3DP-1",
            "units": ["case-v1-#1"],
            "params": {"material": "PA12"},
        },
        {
            "ts": "2026-12-08T09:00:00Z",
            "domain": "cad",
            "kind": "observation",
            "target_line": 2,
            "unit": "case-v1-#1",
            "measured": {"inner_width_mm": 54.15, "pcb_fits": True},
            "x_future": 1,
        },
    ]
    path = tmp_path / "engineering-log.jsonl"
    path.write_text("".join(log.serialize(line) + "\n" for line in lines), encoding="utf-8")
    report = log.verify(path)
    assert report["passed"] and report["status"] == "warn"
    assert _ids(report) == {"log.unknown_field"}
    naive = {**lines[0], "ts": "2026-12-06T14:00:00"}
    assert "log.ts" in {item.id for item in log.check_entry(naive, 1, [])}
