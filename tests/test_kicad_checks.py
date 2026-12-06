"""ERC/DRC wrappers driven by a fake kicad-cli; the real tool is optional."""

import json
import os
import stat
import sys
import textwrap

import pytest

from kicad_partspec.kicad import cli
from kicad_partspec.verify.kicad_checks import run_drc, run_erc

FAKE = textwrap.dedent(f"""\
    #!{sys.executable}
    import json, os, sys
    args = sys.argv[1:]
    if args == ["--version"]:
        print("9.0.0"); sys.exit(0)
    with open(os.environ["FAKE_ARGS"], "w") as handle:
        json.dump(args, handle)
    report = os.environ.get("FAKE_REPORT", "")
    if report:
        with open(args[args.index("--output") + 1], "w") as handle:
            handle.write(report)
    sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
""")


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    script = tmp_path / "kicad-cli"
    script.write_text(FAKE)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(cli, "CLI_COMMAND", str(script))
    monkeypatch.setenv("FAKE_ARGS", str(tmp_path / "args.json"))

    def configure(report, exit_code=0):
        monkeypatch.setenv("FAKE_REPORT", report if isinstance(report, str) else json.dumps(report))
        monkeypatch.setenv("FAKE_EXIT", str(exit_code))
        return tmp_path / "args.json"

    return configure


def _ids(report):
    return {finding["id"] for finding in report["findings"]}


def test_erc_maps_errors_warnings_and_exclusions(fake_cli, tmp_path):
    schematic = tmp_path / "board.kicad_sch"
    schematic.write_text("(kicad_sch)")
    args = fake_cli(
        {
            "kicad_version": "9.0.0",
            "sheets": [
                {
                    "path": "/",
                    "violations": [
                        {
                            "type": "pin_not_connected",
                            "severity": "error",
                            "description": "Pin not connected",
                            "items": [{"description": "Symbol U1 Pin 3 [EN, Input, Line]"}],
                        },
                        {
                            "type": "lib_symbol_mismatch",
                            "severity": "warning",
                            "description": "Symbol differs from library",
                        },
                        {"type": "pin_not_driven", "severity": "exclusion", "description": "excluded in KiCad"},
                    ],
                }
            ],
        }
    )
    report = run_erc(schematic)
    assert report["status"] == "fail" and report["excluded"] == 1
    assert _ids(report) == {"erc.pin_not_connected", "erc.lib_symbol_mismatch"}
    assert report["findings"][0]["refs"] == ["Symbol U1 Pin 3 [EN, Input, Line]"]
    called = json.loads(args.read_text())
    assert called[:2] == ["sch", "erc"] and "--severity-all" in called and called[-1] == str(schematic)


def test_drc_reads_violations_unconnected_and_parity(fake_cli, tmp_path):
    pcb = tmp_path / "board.kicad_pcb"
    pcb.write_text("(kicad_pcb)")
    args = fake_cli(
        {
            "violations": [],
            "unconnected_items": [{"type": "unconnected_items", "severity": "error"}],
            "schematic_parity": [{"type": "missing_footprint", "severity": "warning"}],
        }
    )
    report = run_drc(pcb, schematic_parity=True)
    assert _ids(report) == {"drc.unconnected.unconnected_items", "drc.parity.missing_footprint"}
    assert "--schematic-parity" in json.loads(args.read_text())
    fake_cli({"violations": [], "unconnected_items": [], "schematic_parity": []})
    assert run_drc(pcb)["status"] == "pass"


def test_cli_failures_are_failures_not_passes(fake_cli, tmp_path):
    pcb = tmp_path / "board.kicad_pcb"
    pcb.write_text("(kicad_pcb)")
    fake_cli("", exit_code=3)
    assert _ids(run_drc(pcb)) == {"drc.cli_failed"}
    fake_cli("{not json")
    assert _ids(run_drc(pcb)) == {"drc.report_invalid"}
    assert _ids(run_drc(tmp_path / "missing.kicad_pcb")) == {"drc.input"}


def test_missing_kicad_cli_is_not_run(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "CLI_COMMAND", os.fspath(tmp_path / "no-such-kicad-cli"))
    schematic = tmp_path / "board.kicad_sch"
    schematic.write_text("(kicad_sch)")
    report = run_erc(schematic)
    assert report["status"] == "not_run" and _ids(report) == {"erc.unavailable"}


def test_library_load_exports_or_fails(fake_cli, tmp_path, monkeypatch):
    from kicad_partspec.verify.kicad_checks import run_library_load

    library = tmp_path / "parts.kicad_sym"
    library.write_text("(kicad_symbol_lib)")
    args = fake_cli("")
    report = run_library_load(library)
    assert report["status"] == "fail" and _ids(report) == {"library.load_failed"}
    assert json.loads(args.read_text())[:3] == ["sym", "export", "svg"]
    assert _ids(run_library_load(tmp_path / "board.kicad_pcb")) == {"library.input"}
    monkeypatch.setattr(cli, "CLI_COMMAND", os.fspath(tmp_path / "no-such-kicad-cli"))
    assert run_library_load(library)["status"] == "not_run"
