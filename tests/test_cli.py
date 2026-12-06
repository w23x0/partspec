"""End-to-end CLI runs on a copy of the example design."""

import json

import pytest

from conftest import HAS_PDFTOTEXT
from kicad_partspec import __version__
from kicad_partspec.cli import main


def _run(capsys, *argv):
    code = main([str(item) for item in argv])
    out = capsys.readouterr().out
    return code, json.loads(out) if out.strip().startswith("{") else out


def test_version(capsys):
    with pytest.raises(SystemExit):
        main(["--version"])
    assert __version__ in capsys.readouterr().out


def test_order_and_bench_commands_on_the_examples(project, capsys):
    code, report = _run(
        capsys,
        "jlc-check",
        "--bom",
        project / "jlc/bom.csv",
        "--cpl",
        project / "jlc/cpl.csv",
        "--netlist",
        project / "board.net",
    )
    assert code == 0 and report["status"] == "warn"
    sheet, markdown = project / "sheet.json", project / "sheet.md"
    code, report = _run(
        capsys,
        "testability-check",
        project / "testability.json",
        "--netlist",
        project / "board.net",
        "--sheet-out",
        sheet,
        "--markdown-out",
        markdown,
    )
    assert code == 0 and sheet.is_file() and markdown.read_text().startswith("# Bring-up")
    code, _ = _run(
        capsys,
        "testability-check",
        project / "testability.json",
        "--netlist",
        project / "board.net",
        "--sheet-out",
        sheet,
    )
    assert code != 0  # never overwrite a filled-in sheet
    code, report = _run(capsys, "circuit-import", project / "circuit-import.json")
    assert code == 1 and report["status"] == "fail"  # the example's 22 uF minimum fails after tolerance
    assert {item["id"] for item in report["findings"]} == {"circuit.requirement_failed"}
    code, report = _run(capsys, "circuit-check", project / "circuit.json")
    assert report["passed"] is (code == 0)


def test_log_commands_append_from_a_filled_sheet(project, capsys):
    log = project / "engineering-log.jsonl"
    sheet = project / "sheet.json"
    main(
        [
            "testability-check",
            str(project / "testability.json"),
            "--netlist",
            str(project / "board.net"),
            "--sheet-out",
            str(sheet),
        ]
    )
    capsys.readouterr()
    data = json.loads(sheet.read_text())
    data["steps"][1]["items"][0]["measured"] = 5.02
    sheet.write_text(json.dumps(data))
    code, report = _run(
        capsys,
        "log",
        "add-obs",
        "--log",
        log,
        "--target-line",
        2,
        "--unit",
        "revA-#2",
        "--sheet",
        sheet,
        "--ts",
        "2026-12-10T09:00:00+08:00",
    )
    assert code == 0 and report["line"] == 4 and report["entry"]["measured"] == {"rail_vbus_v": 5.02}
    code, report = _run(
        capsys,
        "log",
        "add-order",
        "--log",
        log,
        "--decision-line",
        3,
        "--order-ref",
        "X",
        "--unit",
        "u1",
        "--process",
        "pcb_bare",
    )
    assert code == 1 and not report["appended"]  # line 3 is an observation
    code, report = _run(
        capsys,
        "log",
        "add-decision",
        "--log",
        log,
        "--fact",
        "R5 改为 JP1",
        "--basis",
        "measurement",
        "--artifact",
        "board.net",
        "--commit",
        "working-tree",
    )
    assert code == 0 and report["line"] == 5
    code, report = _run(capsys, "log", "verify", "--log", log, "--check-files")
    assert code == 0 and report["lines"] == 5


@pytest.mark.skipif(not HAS_PDFTOTEXT, reason="pdftotext not installed")
def test_quote_check_on_a_pin_table(project, datasheet, capsys):
    code, report = _run(capsys, "quote-check", project / "pins/xmpl-4.json", "--pdf", datasheet)
    assert code == 0 and report["matched"] == 4


def test_erc_drc_without_files_or_kicad_is_never_a_pass(project, capsys, monkeypatch):
    from kicad_partspec.kicad import cli

    monkeypatch.setattr(cli, "CLI_COMMAND", str(project / "no-kicad-cli"))
    pcb = project / "board.kicad_pcb"
    pcb.write_text("(kicad_pcb)")
    code, report = _run(capsys, "erc-drc", "--pcb", pcb)
    assert code == 1 and report["status"] == "not_run"


def test_unreadable_inputs_exit_2(project, capsys):
    code, _ = _run(capsys, "jlc-check", "--bom", project / "missing.csv", "--cpl", project / "jlc/cpl.csv")
    assert code == 2
    code, _ = _run(capsys, "quote-check", project / "pins/xmpl-4.json", "--pdf", project / "missing.pdf")
    assert code == 2
