"""Testability check and bring-up sheet on the example board netlist."""

import copy
import json

import pytest

from conftest import EXAMPLES
from kicad_partspec.netlist import parse_xml
from kicad_partspec.testability import Board, sheet_markdown, sheet_readings, slug
from kicad_partspec.testability import testability_check as check

CONFIG = json.loads((EXAMPLES / "testability.json").read_text())


def _board():
    netlist, _ = parse_xml((EXAMPLES / "board.net").read_bytes())
    assert netlist is not None
    return Board.from_netlist(netlist)


def _ids(report):
    return {finding["id"] for finding in report["findings"]}


def test_example_board_is_reachable_and_expands_a_two_step_sheet():
    report = check(CONFIG, _board())
    assert report["passed"] and report["status"] == "warn"
    assert _ids(report) == {"testability.no_test_point"}  # LED_A only, a signal
    assert report["nets"]["UART_TX"]["probes"] == ["TP4.1", "J2.2"]
    sheet = report["sheet"]
    resistance, voltage = (step["items"] for step in sheet["steps"])
    assert [item["net"] for item in voltage] == ["VBUS", "+3V3"]
    assert voltage[1]["break_point"] == "R5"
    assert voltage[1]["log_key"] == "rail_3v3_v" and resistance[0]["log_key"] == "resistance_vbus_gnd_ohm"
    assert all(item["measured"] is None for item in resistance + voltage)
    assert report["coverage"]["physical_measurement"] == "not_run"
    assert "| 2.2 | +3V3 |" in sheet_markdown(sheet)


def test_missing_rails_and_unreachable_power_fail():
    config = copy.deepcopy(CONFIG)
    config["rails"].append({"net": "+1V8", "min_v": 1.7, "max_v": 1.9})
    config["rails"][0]["net"] = "VIN"
    report = check(config, _board())
    assert not report["passed"]
    assert {"testability.net_missing", "testability.rail_from"} <= _ids(report)


def test_isolated_rail_needs_a_break_point_and_cycles_fail():
    board = _board()
    board.zero_ohm.clear()
    report = check(CONFIG, board)
    assert "testability.no_break_point" in _ids(report)
    config = copy.deepcopy(CONFIG)
    config["rails"][0]["from"] = "+3V3"
    report = check(config, _board())
    assert "testability.rail_cycle" in _ids(report) and report["sheet"] is None


def test_schema_errors_and_bad_access_points_fail():
    assert not check({"schema": "x"}, _board())["passed"]
    config = copy.deepcopy(CONFIG)
    config["access_points"] = ["J2.9"]
    config["rails"][1]["min_v"] = 4
    ids = _ids(check(config, _board()))
    assert {"testability.access_point", "testability.rail_limits"} <= ids


def test_circuit_documents_work_like_netlists():
    circuit = {
        "schema": "partspec.circuit/v1",
        "components": [{"ref": "TP1", "kind": "part"}, {"ref": "TP2", "kind": "part"}],
        "nets": [{"name": "GND", "pins": ["TP1.1"]}, {"name": "VCC", "pins": ["TP2.1"]}],
    }
    board, findings = Board.from_circuit(circuit)
    assert board is not None and not findings
    report = check(
        {"schema": "partspec.testability/v1", "ground": "GND", "rails": [{"net": "VCC", "min_v": 3, "max_v": 3.6}]},
        board,
    )
    assert report["status"] == "pass"
    assert Board.from_circuit({"schema": "other"})[0] is None


def test_sheet_readings_feed_the_engineering_log():
    sheet = check(CONFIG, _board())["sheet"]
    with pytest.raises(ValueError):
        sheet_readings(sheet)
    sheet["steps"][1]["items"][1]["measured"] = 3.29
    assert sheet_readings(sheet) == {"rail_3v3_v": 3.29}
    assert slug("+3V3") == "3v3" and slug("VBUS") == "vbus"
