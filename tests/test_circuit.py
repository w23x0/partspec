"""Physical-pin circuit checks, pin tables and KiCad XML import; no KiCad or subprocesses."""

import pytest

from kicad_partspec.circuit import check_circuit
from kicad_partspec.netlist import import_xml, parse_xml, passive_value
from kicad_partspec.pins import check_pin_table


def _part():
    return {
        "mpn": "SYNTH-3",
        "lcsc": "C123",
        "pins": [
            {
                "number": str(index),
                "name": name,
                "electrical_type": kind,
                "source": {"page": 1, "quote": f"{index} {name}"},
            }
            for index, name, kind in [(1, "OUT", "output"), (2, "IN", "input"), (3, "NC", "no_connect")]
        ],
    }


def _capacitors():
    return {
        "schema": "partspec.circuit/v1",
        "components": [
            {"ref": "C1", "kind": "capacitor", "capacitance_f": 10e-6, "tolerance": 0.2},
            {"ref": "C2", "kind": "capacitor", "capacitance_f": 15e-6, "tolerance": 0.1},
            {"ref": "C3", "kind": "capacitor", "capacitance_f": 100e-6, "tolerance": 0.1},
        ],
        "nets": [
            {"name": "VOUT", "pins": ["C1.1", "C2.1"]},
            {"name": "GND", "pins": ["C1.2", "C2.2", "C3.2"]},
            {"name": "OTHER", "pins": ["C3.1"]},
        ],
        "requirements": [{"id": "bulk", "kind": "capacitance_between", "nets": ["VOUT", "GND"], "min_f": 22e-6}],
    }


def test_pin_tables_are_minimal_and_strict():
    assert check_pin_table(_part()) == []
    legacy = {**_part(), "manufacturer": "x", "package": {"family": "SOT-23"}}
    assert check_pin_table(legacy) == []  # extra keys of a larger description are ignored
    broken = _part()
    broken["lcsc"] = "5446"
    broken["pins"][1]["number"] = 2
    broken["pins"][2]["number"] = "1"
    broken["pins"][0]["electrical_type"] = "analog"
    broken["pins"][0]["source"] = {"page": 0, "quote": ""}
    paths = {finding.path for finding in check_pin_table(broken, "parts.u")}
    assert paths == {
        "parts.u.lcsc",
        "parts.u.pins[1].number",
        "parts.u.pins[2].number",
        "parts.u.pins[0].electrical_type",
        "parts.u.pins[0].source",
    }
    assert check_pin_table({"mpn": "x", "pins": []})[0].path == "pins"


def test_capacitance_uses_tolerance_and_only_directly_parallel_parts():
    plan = _capacitors()
    result = check_circuit(plan)
    assert not result["passed"] and result["status"] == "fail"
    actual = result["requirements"][0]["actual"]
    assert actual["farads"] == pytest.approx(21.5e-6)
    assert actual["components"] == ["C1", "C2"]
    plan["requirements"][0]["basis"] = "nominal"
    result = check_circuit(plan)
    assert result["passed"] and result["status"] == "pass"
    assert result["requirements"][0]["actual"]["farads"] == pytest.approx(25e-6)


def test_missing_tolerance_and_unsupported_requirements_cannot_pass():
    plan = _capacitors()
    del plan["components"][0]["tolerance"]
    plan["requirements"].append({"id": "unknown", "kind": "simulate_everything"})
    result = check_circuit(plan)
    assert not result["passed"]
    assert {f["id"] for f in result["findings"]} >= {"circuit.tolerance_required", "circuit.requirement_kind"}
    assert result["coverage"]["requirements_requested"] == 2
    assert result["coverage"]["requirements_evaluated"] == 0
    empty = check_circuit({})
    assert empty["coverage"]["connectivity"] == "not_run" and empty["status"] == "fail"


def test_physical_pins_duplicate_wiring_no_connect_and_drivers_are_checked():
    plan = {
        "schema": "partspec.circuit/v1",
        "parts": {"chip": _part()},
        "components": [{"ref": ref, "kind": "part", "part": "chip"} for ref in ("U1", "U2")],
        "nets": [{"name": "A", "pins": ["U1.1", "U2.2"]}, {"name": "B", "pins": ["U2.1", "U1.2"]}],
    }
    result = check_circuit(plan)
    assert result["passed"] and result["status"] == "warn"  # connectivity only: no requirements given
    plan["nets"][0]["pins"] += ["U1.OUT", "U1.3", "U2.1"]
    result = check_circuit(plan)
    assert {f["id"] for f in result["findings"]} >= {
        "circuit.pin_missing",
        "circuit.no_connect",
        "circuit.driver_conflict",
        "circuit.pin_reused",
    }


def test_invalid_pin_table_blocks_the_part():
    plan = {
        "schema": "partspec.circuit/v1",
        "parts": {"chip": {"mpn": "x", "pins": "none"}},
        "components": [{"ref": "U1", "kind": "part", "part": "chip"}],
        "nets": [{"name": "A", "pins": ["U1.1"]}],
    }
    ids = {f["id"] for f in check_circuit(plan)["findings"]}
    assert {"pins.invalid", "circuit.part_missing"} <= ids


def test_topology_and_voltage_constraints_expose_actual_values():
    plan = _capacitors()
    plan["components"][0]["rated_voltage_v"] = 6.3
    plan["requirements"] = [
        {"id": "joined", "kind": "same_net", "pins": ["C1.1", "C2.1"]},
        {"id": "separated", "kind": "separate_nets", "pins": ["C1.1", "C2.1"]},
        {"id": "rating", "kind": "voltage_rating", "ref": "C1", "min_v": 10},
    ]
    result = check_circuit(plan)
    assert [item["passed"] for item in result["requirements"]] == [True, False, False]
    assert result["requirements"][2]["actual"] == 6.3
    assert result["coverage"]["simulation"] == "not_run"


def test_dnp_capacitors_do_not_satisfy_assembly_requirements():
    plan = _capacitors()
    plan["requirements"][0]["basis"] = "nominal"
    plan["components"][1]["populated"] = False
    result = check_circuit(plan)
    assert not result["passed"]
    assert result["requirements"][0]["actual"]["components"] == ["C1"]


def test_eda_labels_preserve_scale_and_reject_ambiguous_values():
    for label, kind, expected in [
        ("4k7", "resistor", 4700),
        ("4.7 kΩ", "resistor", 4700),
        ("0R", "resistor", 0),
        ("10m", "resistor", 0.01),
        ("10M", "resistor", 10e6),
        ("2u2", "capacitor", 2.2e-6),
        ("100nF", "capacitor", 100e-9),
        ("22µF", "capacitor", 22e-6),
    ]:
        assert passive_value(label, kind) == pytest.approx(expected)
    for label, kind in [("22", "capacitor"), ("10k 1%", "resistor"), ("1e999F", "capacitor")]:
        with pytest.raises(ValueError):
            passive_value(label, kind)


XML = b"""<export version="E"><components>
  <comp ref="U1"><value>SYNTH-3</value><footprint>Project:Package</footprint><fields><field name="LCSC">C123</field></fields></comp>
  <comp ref="C7"><value>22uF</value><property name="dnp"/></comp>
  <comp ref="TP1"><value>TP</value><property name="exclude_from_bom"/></comp>
  </components><nets>
  <net name="OUT"><node ref="U1" pin="1"/><node ref="C7" pin="1"/><node ref="TP1" pin="1"/></net>
  <net name="RETURN"><node ref="U1" pin="2"/><node ref="C7" pin="2"/></net>
  <net name="unused"><node ref="U1" pin="3" pintype="no_connect"/></net>
  </nets></export>"""


def test_raw_parse_keeps_flags_fields_and_physical_pins():
    netlist, findings = parse_xml(XML)
    assert not findings and netlist is not None
    assert netlist.component("U1").fields == {"LCSC": "C123"}
    assert netlist.component("C7").dnp and not netlist.component("U1").dnp
    assert netlist.component("TP1").exclude_from_bom
    assert [node.pin for node in netlist.net("OUT").nodes] == ["1", "1", "1"]
    for bad in (
        b"<x/>",
        b"<!DOCTYPE x><export/>",
        b"<export><components/><nets><net name='A'><node ref='Z9' pin='1'/></net></nets></export>",
    ):
        assert parse_xml(bad)[0] is None


def test_xml_import_preserves_actual_pins_dnp_and_explicit_no_connects():
    bindings = {
        "U1": {"pins_path": "chip.json", "expected_footprint": "Project:Package"},
        "C7": {"kind": "capacitor", "tolerance": 0.2},
        "TP1": {"kind": "resistor", "resistance_ohm": 0},
    }
    circuit, findings = import_xml(XML, bindings, {"U1": _part()})
    assert circuit is not None and not [f for f in findings if f.status == "fail"]
    assert circuit["nets"][0] == {"name": "OUT", "pins": ["U1.1", "C7.1", "TP1.1"]}
    assert "U1.3" in circuit["unconnected"]
    assert circuit["components"][1]["populated"] is False
    assert circuit["parts"]["U1"]["mpn"] == "SYNTH-3"
    del bindings["C7"]
    circuit, findings = import_xml(XML, bindings, {"U1": _part()})
    assert circuit is None and any(f.id == "netlist.binding_missing" for f in findings)
    bindings["C7"] = {"kind": "capacitor"}
    bindings["U1"]["expected_footprint"] = "Project:Other"
    circuit, findings = import_xml(XML, bindings, {"U1": _part()})
    assert circuit is None and any(f.id == "netlist.footprint_mismatch" for f in findings)
